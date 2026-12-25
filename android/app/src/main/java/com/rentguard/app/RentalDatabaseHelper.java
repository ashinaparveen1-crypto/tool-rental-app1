package com.rentguard.app;

import android.content.ContentValues;
import android.content.Context;
import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;
import android.database.sqlite.SQLiteOpenHelper;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Calendar;
import java.util.Date;
import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.TimeZone;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import org.json.JSONArray;
import org.json.JSONObject;

/**
 * Local Java SQLite implementation of the RentGuard API contract (v2).
 * Includes 15 rental tools, usernames, customer directory, advanced booking/ID/deposit fields,
 * atomic anti-double-booking transactions, PBKDF2 security, and native owner notifications.
 */
public class RentalDatabaseHelper extends SQLiteOpenHelper {
    private static final String DB_NAME = "rentguard_local.db";
    private static final int DB_VERSION = 2;

    private final Context appContext;

    public RentalDatabaseHelper(Context context) {
        super(context.getApplicationContext(), DB_NAME, null, DB_VERSION);
        this.appContext = context.getApplicationContext();
    }

    @Override
    public void onConfigure(SQLiteDatabase db) {
        super.onConfigure(db);
        db.setForeignKeyConstraintsEnabled(true);
    }

    @Override
    public void onCreate(SQLiteDatabase db) {
        db.execSQL("CREATE TABLE users (" +
                "id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE, name TEXT NOT NULL, email TEXT NOT NULL UNIQUE, " +
                "phone TEXT NOT NULL DEFAULT '', address TEXT NOT NULL DEFAULT '', " +
                "role TEXT NOT NULL CHECK(role IN ('owner','customer')), " +
                "password_hash TEXT NOT NULL, created_at TEXT NOT NULL)");

        db.execSQL("CREATE TABLE sessions (" +
                "token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL, created_at TEXT NOT NULL, " +
                "expires_at TEXT NOT NULL, FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE)");

        db.execSQL("CREATE TABLE items (" +
                "id INTEGER PRIMARY KEY AUTOINCREMENT, sku TEXT NOT NULL UNIQUE, name TEXT NOT NULL, " +
                "category TEXT NOT NULL, daily_rate REAL NOT NULL, deposit_amount REAL NOT NULL DEFAULT 0, " +
                "total_stock INTEGER NOT NULL, description TEXT NOT NULL DEFAULT '', specs TEXT NOT NULL DEFAULT '', " +
                "condition_note TEXT NOT NULL DEFAULT 'GOOD', icon_key TEXT NOT NULL DEFAULT 'tool', " +
                "is_active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL)");

        db.execSQL("CREATE TABLE bookings (" +
                "id INTEGER PRIMARY KEY AUTOINCREMENT, booking_code TEXT NOT NULL UNIQUE, " +
                "idempotency_key TEXT UNIQUE, item_id INTEGER NOT NULL, user_id INTEGER NOT NULL, " +
                "customer_name TEXT NOT NULL, customer_username TEXT NOT NULL DEFAULT '', " +
                "customer_phone TEXT NOT NULL, alternate_phone TEXT NOT NULL DEFAULT '', " +
                "customer_email TEXT NOT NULL DEFAULT '', customer_address TEXT NOT NULL DEFAULT '', " +
                "id_proof_type TEXT NOT NULL DEFAULT 'NONE', id_proof_number TEXT NOT NULL DEFAULT '', " +
                "delivery_mode TEXT NOT NULL DEFAULT 'SELF_PICKUP', delivery_address TEXT NOT NULL DEFAULT '', " +
                "event_purpose TEXT NOT NULL DEFAULT '', emergency_contact TEXT NOT NULL DEFAULT '', " +
                "special_notes TEXT NOT NULL DEFAULT '', " +
                "start_date TEXT NOT NULL, end_date TEXT NOT NULL, days_count INTEGER NOT NULL, " +
                "quantity INTEGER NOT NULL, daily_rate REAL NOT NULL, total_amount REAL NOT NULL, " +
                "advance_paid REAL NOT NULL DEFAULT 0, deposit_collected REAL NOT NULL DEFAULT 0, " +
                "deposit_status TEXT NOT NULL DEFAULT 'PENDING', late_fee REAL NOT NULL DEFAULT 0, damage_fee REAL NOT NULL DEFAULT 0, " +
                "balance_due REAL NOT NULL, payment_status TEXT NOT NULL, status TEXT NOT NULL, " +
                "checked_out_at TEXT, returned_at TEXT, return_condition TEXT, return_notes TEXT DEFAULT '', " +
                "created_at TEXT NOT NULL, updated_at TEXT NOT NULL, " +
                "FOREIGN KEY(item_id) REFERENCES items(id), FOREIGN KEY(user_id) REFERENCES users(id))");

        db.execSQL("CREATE TABLE payments (" +
                "id INTEGER PRIMARY KEY AUTOINCREMENT, booking_id INTEGER NOT NULL, amount REAL NOT NULL, " +
                "method TEXT NOT NULL, reference TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '', " +
                "recorded_by INTEGER, recorded_at TEXT NOT NULL, " +
                "FOREIGN KEY(booking_id) REFERENCES bookings(id) ON DELETE CASCADE)");

        db.execSQL("CREATE TABLE notifications (" +
                "id INTEGER PRIMARY KEY AUTOINCREMENT, booking_id INTEGER, event_type TEXT NOT NULL, " +
                "title TEXT NOT NULL, message TEXT NOT NULL, is_read INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL)");

        db.execSQL("CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)");

        seedDefaults(db);
    }

    @Override
    public void onUpgrade(SQLiteDatabase db, int oldVersion, int newVersion) {
        if (oldVersion < 2) {
            ensureColumn(db, "users", "username", "TEXT");
            ensureColumn(db, "users", "address", "TEXT NOT NULL DEFAULT ''");
            ensureColumn(db, "bookings", "customer_username", "TEXT NOT NULL DEFAULT ''");
            ensureColumn(db, "bookings", "alternate_phone", "TEXT NOT NULL DEFAULT ''");
            ensureColumn(db, "bookings", "customer_email", "TEXT NOT NULL DEFAULT ''");
            ensureColumn(db, "bookings", "customer_address", "TEXT NOT NULL DEFAULT ''");
            ensureColumn(db, "bookings", "id_proof_type", "TEXT NOT NULL DEFAULT 'NONE'");
            ensureColumn(db, "bookings", "id_proof_number", "TEXT NOT NULL DEFAULT ''");
            ensureColumn(db, "bookings", "delivery_mode", "TEXT NOT NULL DEFAULT 'SELF_PICKUP'");
            ensureColumn(db, "bookings", "delivery_address", "TEXT NOT NULL DEFAULT ''");
            ensureColumn(db, "bookings", "emergency_contact", "TEXT NOT NULL DEFAULT ''");
            ensureColumn(db, "bookings", "special_notes", "TEXT NOT NULL DEFAULT ''");
            ensureColumn(db, "bookings", "deposit_collected", "REAL NOT NULL DEFAULT 0");
            ensureColumn(db, "bookings", "deposit_status", "TEXT NOT NULL DEFAULT 'PENDING'");
            seedDefaults(db);
        }
    }

    private void ensureColumn(SQLiteDatabase db, String table, String col, String def) {
        boolean found = false;
        try (Cursor c = db.rawQuery("PRAGMA table_info(" + table + ")", null)) {
            while (c.moveToNext()) {
                if (col.equals(c.getString(1))) { found = true; break; }
            }
        }
        if (!found) db.execSQL("ALTER TABLE " + table + " ADD COLUMN " + col + " " + def);
    }

    private String utcNow() {
        SimpleDateFormat sdf = new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.US);
        sdf.setTimeZone(TimeZone.getTimeZone("UTC"));
        return sdf.format(new Date());
    }

    private String todayIso(int offsetDays) {
        Calendar cal = Calendar.getInstance();
        cal.add(Calendar.DAY_OF_MONTH, offsetDays);
        SimpleDateFormat sdf = new SimpleDateFormat("yyyy-MM-dd", Locale.US);
        return sdf.format(cal.getTime());
    }

    private long daysBetweenInclusive(String startIso, String endIso) throws Exception {
        SimpleDateFormat sdf = new SimpleDateFormat("yyyy-MM-dd", Locale.US);
        sdf.setLenient(false);
        Date d1 = sdf.parse(startIso);
        Date d2 = sdf.parse(endIso);
        if (d1 == null || d2 == null) throw new IllegalArgumentException("Invalid date.");
        return ((d2.getTime() - d1.getTime()) / 86400000L) + 1;
    }

    private String normalizeUsername(String raw, String fallbackEmail) {
        String s = raw == null ? "" : raw.trim().toLowerCase(Locale.US);
        while (s.startsWith("@")) s = s.substring(1);
        if (s.isEmpty() && fallbackEmail != null && fallbackEmail.contains("@")) {
            s = fallbackEmail.substring(0, fallbackEmail.indexOf('@')).toLowerCase(Locale.US);
        }
        s = s.replaceAll("[^a-z0-9._\\-]", ".");
        if (s.length() < 3) s = "user." + SecurityUtils.randomHex(2);
        return s.length() > 32 ? s.substring(0, 32) : s;
    }

    private String maskIdProof(String val) {
        if (val == null || val.isEmpty()) return "";
        if (val.length() <= 4) return "****";
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < val.length() - 4; i++) sb.append('*');
        sb.append(val.substring(val.length() - 4));
        return sb.toString();
    }

    private void seedDefaults(SQLiteDatabase db) {
        String now = utcNow();

        if (!existsUser(db, "owner@rentguard.local")) {
            ContentValues owner = new ContentValues();
            owner.put("username", "owner");
            owner.put("name", "Shop Owner");
            owner.put("email", "owner@rentguard.local");
            owner.put("phone", "+91 98765 00001");
            owner.put("address", "Main Market Road, Shop #12");
            owner.put("role", "owner");
            owner.put("password_hash", SecurityUtils.hashPassword("Owner@12345"));
            owner.put("created_at", now);
            db.insert("users", null, owner);
        } else {
            db.execSQL("UPDATE users SET username=COALESCE(username,'owner') WHERE email='owner@rentguard.local'");
        }

        String[][] customers = new String[][]{
                {"ravi.kumar", "Ravi Kumar", "customer@rentguard.local", "+91 98765 43210", "42 MG Road, Indiranagar, Bengaluru"},
                {"priya.sharma", "Priya Sharma", "priya@rentguard.local", "+91 98450 22114", "18 Lake View Residency, Jayanagar"},
                {"arjun.patel", "Arjun Patel", "arjun@rentguard.local", "+91 99001 77882", "Plot 7, Industrial Estate, Peenya"},
                {"meena.nair", "Meena Nair", "meena@rentguard.local", "+91 97412 66335", "105 Palm Grove Enclave, Whitefield"},
        };
        for (String[] cu : customers) {
            if (!existsUser(db, cu[2])) {
                ContentValues cv = new ContentValues();
                cv.put("username", cu[0]);
                cv.put("name", cu[1]);
                cv.put("email", cu[2]);
                cv.put("phone", cu[3]);
                cv.put("address", cu[4]);
                cv.put("role", "customer");
                cv.put("password_hash", SecurityUtils.hashPassword("User@12345"));
                cv.put("created_at", now);
                db.insert("users", null, cv);
            } else {
                db.execSQL("UPDATE users SET username=COALESCE(username,?) WHERE email=?", new Object[]{cu[0], cu[2]});
            }
        }

        Object[][] items = new Object[][]{
                {"TNT-001", "20x20 Waterproof Canopy Tent", "Tents", 1500.0, 2000.0, 3,
                        "Heavy-duty steel frame event tent suitable for weddings, stalls, and outdoor gatherings.",
                        "20ft × 20ft • UV & Rain Resistant • Sidewalls included", "tent"},
                {"TNT-002", "10x10 Pop-Up Gazebo Tent", "Tents", 650.0, 1000.0, 5,
                        "Quick-fold pop-up gazebo for exhibitions, birthday events, and market booths.",
                        "10ft × 10ft • 5-min setup • Carry bag", "tent"},
                {"TNT-003", "30x40 Wedding Shamiyana Marquee", "Tents", 3500.0, 5000.0, 2,
                        "Large ceremonial marquee tent with draped ceiling liner and heavy anchor stakes.",
                        "30ft × 40ft • Fire-retardant fabric • Crew setup advised", "tent"},
                {"SPK-001", "JBL PartyBox 710 Speaker", "Speakers", 1200.0, 1500.0, 2,
                        "High-output 800W Bluetooth party speaker with dynamic lights and bass boost.",
                        "800W RMS • Splashproof • Mic/Guitar input", "speaker"},
                {"SPK-002", "Dual PA Sound System + 2 Mics", "Speakers", 2200.0, 3000.0, 2,
                        "Complete stage PA setup with mixer, twin 15-inch tops, stands, and wireless mics.",
                        "2000W Peak • 6-Channel Mixer • 2 Wireless Mics", "speaker"},
                {"SPK-003", "Cordless Collar & Handheld Mic Kit", "Speakers", 500.0, 750.0, 4,
                        "Dual-channel UHF wireless microphone kit for speeches, stage anchors, and meetings.",
                        "100m range • Receiver + 2 Mics • AA batteries", "speaker"},
                {"TLS-001", "Bosch Rotary Hammer Drill", "Tools", 450.0, 800.0, 4,
                        "Heavy-duty SDS-Plus rotary hammer for concrete drilling, chiseling, and masonry.",
                        "800W • 3 Modes • SDS-Plus Bit Set", "drill"},
                {"TLS-002", "High-Pressure Washer 180 Bar", "Tools", 700.0, 1200.0, 2,
                        "Commercial electric pressure washer for driveways, vehicles, and construction cleanup.",
                        "180 Bar • 2500W • 10m Reinforced Hose", "washer"},
                {"TLS-003", "Bosch Angle Grinder 850W", "Tools", 300.0, 500.0, 5,
                        "Compact metal and tile angle grinder with guard, side handle, and cutting disc.",
                        "850W • 100mm Disc • 12,000 RPM • Safety Guard", "tool"},
                {"TLS-004", "Concrete Vibrator Machine", "Tools", 850.0, 1500.0, 2,
                        "Electric needle vibrator for dense slab, column, and beam concrete compaction.",
                        "2 HP Motor • 40mm Needle • 4m Flexible Shaft", "tool"},
                {"TLS-005", "Aluminum Extension Ladder 24ft", "Tools", 400.0, 700.0, 3,
                        "Lightweight industrial double-section ladder with anti-slip rubber shoes.",
                        "24ft max height • 150 kg load • Locking rungs", "tool"},
                {"TLS-006", "Circular Wood Cutting Saw 1400W", "Tools", 550.0, 900.0, 3,
                        "Precision handheld circular saw for plywood, shuttering planks, and carpentry.",
                        "1400W • 185mm Carbide Blade • Bevel Guide", "drill"},
                {"PWR-001", "5 kVA Portable Petrol Generator", "Power", 1800.0, 3500.0, 2,
                        "Silent-type backup generator for outdoor events, sound rigs, and power tools.",
                        "5 kVA • 230V AC • 8-hr runtime", "power"},
                {"LGT-001", "LED Stage Par Light Kit (4 Units)", "Lighting", 800.0, 1000.0, 3,
                        "RGBW DMX stage par lights with tripod stand and wireless remote controller.",
                        "4×180W LED • Sound Active • DMX512", "light"},
                {"FRN-001", "Folding Banquet Chair Set (10 pcs)", "Furniture", 350.0, 500.0, 8,
                        "Sturdy cushioned folding chairs bundled in sets of 10 for quick venue setup.",
                        "Set of 10 • Steel Frame • Stackable", "chair"},
        };

        for (Object[] it : items) {
            if (!existsItemSku(db, (String) it[0])) {
                ContentValues cv = new ContentValues();
                cv.put("sku", (String) it[0]);
                cv.put("name", (String) it[1]);
                cv.put("category", (String) it[2]);
                cv.put("daily_rate", (Double) it[3]);
                cv.put("deposit_amount", (Double) it[4]);
                cv.put("total_stock", (Integer) it[5]);
                cv.put("description", (String) it[6]);
                cv.put("specs", (String) it[7]);
                cv.put("icon_key", (String) it[8]);
                cv.put("created_at", now);
                db.insert("items", null, cv);
            }
        }

        if (scalarInt(db, "SELECT COUNT(*) FROM bookings") == 0) {
            insertSeedBooking(db, "customer@rentguard.local", "TNT-001", todayIso(1), todayIso(2), 2,
                    2000.0, "UPI", "UPI-408299182", 4000.0, "HELD", "SHOP_DELIVERY", "Community Lawn, Sector 4",
                    "Outdoor Reception", "AADHAAR", "4455-8821-3349", "+91 98765 43299",
                    "Suresh +91 98111 22334", "Include 4 sidewall curtains & rope ties.", "CONFIRMED", now);
            insertSeedBooking(db, "priya@rentguard.local", "SPK-001", todayIso(3), todayIso(4), 2,
                    1500.0, "UPI", "UPI-772100451", 3000.0, "HELD", "SELF_PICKUP", "",
                    "Rooftop Birthday Party", "DRIVING_LICENSE", "KA01-2021-88412", "+91 98450 22199",
                    "Rohan +91 98450 99001", "2 power cords + aux cable checked.", "CONFIRMED", now);
            insertSeedBooking(db, "arjun@rentguard.local", "TLS-004", todayIso(0), todayIso(2), 1,
                    0.0, "UNSPECIFIED", "", 1500.0, "HELD", "SELF_PICKUP", "Site B, Hebbal Flyover Rd",
                    "Column Concrete Casting", "COMPANY_ID", "ARJ-BLD-209", "+91 99001 77800",
                    "Foreman Raju +91 99001 11223", "Verified motor shaft & 40mm needle.", "CHECKED_OUT", now);
            insertSeedBooking(db, "meena@rentguard.local", "LGT-001", todayIso(-4), todayIso(-2), 1,
                    2400.0, "CASH", "RCP-901", 1000.0, "REFUNDED", "SHOP_DELIVERY", "105 Palm Grove Clubhouse",
                    "Cultural Stage Event", "VOTER_ID", "KRT-5521094", "", "",
                    "All 4 LED pars, tripod stand & DMX remote included.", "RETURNED", now);
        }
    }

    private boolean existsUser(SQLiteDatabase db, String email) {
        try (Cursor c = db.rawQuery("SELECT id FROM users WHERE email=?", new String[]{email})) {
            return c.moveToFirst();
        }
    }

    private boolean existsItemSku(SQLiteDatabase db, String sku) {
        try (Cursor c = db.rawQuery("SELECT id FROM items WHERE sku=?", new String[]{sku})) {
            return c.moveToFirst();
        }
    }

    private void insertSeedBooking(SQLiteDatabase db, String userEmail, String sku, String sDate, String eDate, int qty,
                                   double advance, String method, String ref, double depCol, String depSt,
                                   String dMode, String dAddr, String purpose, String idType, String idNum,
                                   String altPh, String emerg, String notes, String status, String now) {
        long uid = -1;
        String uName = "", uUsername = "", uPhone = "", uAddr = "";
        try (Cursor uc = db.rawQuery("SELECT id, name, username, phone, address FROM users WHERE email=?", new String[]{userEmail})) {
            if (!uc.moveToFirst()) return;
            uid = uc.getLong(0); uName = uc.getString(1); uUsername = uc.getString(2);
            uPhone = uc.getString(3); uAddr = uc.getString(4);
        }
        long itemId = -1; double rate = 0; String itemName = "";
        try (Cursor ic = db.rawQuery("SELECT id, name, daily_rate FROM items WHERE sku=?", new String[]{sku})) {
            if (!ic.moveToFirst()) return;
            itemId = ic.getLong(0); itemName = ic.getString(1); rate = ic.getDouble(2);
        }
        long days = 2;
        try { days = daysBetweenInclusive(sDate, eDate); } catch (Exception ignored) {}
        double total = Math.round(rate * qty * days * 100.0) / 100.0;
        double balance = Math.max(0.0, Math.round((total - advance) * 100.0) / 100.0);
        String pstatus = balance == 0 ? "PAID" : (advance > 0 ? "PARTIAL" : "UNPAID");
        String code = "TR-" + SecurityUtils.randomHex(3).toUpperCase(Locale.US);

        ContentValues cv = new ContentValues();
        cv.put("booking_code", code);
        cv.put("idempotency_key", "seed-" + code);
        cv.put("item_id", itemId);
        cv.put("user_id", uid);
        cv.put("customer_name", uName);
        cv.put("customer_username", uUsername);
        cv.put("customer_phone", uPhone);
        cv.put("alternate_phone", altPh);
        cv.put("customer_email", userEmail);
        cv.put("customer_address", uAddr);
        cv.put("id_proof_type", idType);
        cv.put("id_proof_number", idNum);
        cv.put("delivery_mode", dMode);
        cv.put("delivery_address", dAddr);
        cv.put("event_purpose", purpose);
        cv.put("emergency_contact", emerg);
        cv.put("special_notes", notes);
        cv.put("start_date", sDate);
        cv.put("end_date", eDate);
        cv.put("days_count", days);
        cv.put("quantity", qty);
        cv.put("daily_rate", rate);
        cv.put("total_amount", total);
        cv.put("advance_paid", advance);
        cv.put("deposit_collected", depCol);
        cv.put("deposit_status", depSt);
        cv.put("balance_due", balance);
        cv.put("payment_status", pstatus);
        cv.put("status", status);
        if ("CHECKED_OUT".equals(status) || "RETURNED".equals(status)) cv.put("checked_out_at", now);
        if ("RETURNED".equals(status)) {
            cv.put("returned_at", now);
            cv.put("return_condition", "GOOD");
            cv.put("return_notes", "All accessories verified. Deposit refunded.");
        }
        cv.put("created_at", now);
        cv.put("updated_at", now);
        long bid = db.insert("bookings", null, cv);

        if (advance > 0) {
            ContentValues pv = new ContentValues();
            pv.put("booking_id", bid);
            pv.put("amount", advance);
            pv.put("method", method);
            pv.put("reference", ref);
            pv.put("notes", "Advance payment record");
            pv.put("recorded_by", uid);
            pv.put("recorded_at", now);
            db.insert("payments", null, pv);
        }
        if ("CONFIRMED".equals(status) || "CHECKED_OUT".equals(status)) {
            ContentValues nv = new ContentValues();
            nv.put("booking_id", bid);
            nv.put("event_type", "NEW_BOOKING");
            nv.put("title", "Order " + code + " • " + uName + " (@" + uUsername + ")");
            nv.put("message", qty + "× " + itemName + " (" + sDate + " to " + eDate + "). Advance ₹" + (int) advance + " | Deposit ₹" + (int) depCol + ".");
            nv.put("is_read", 0);
            nv.put("created_at", now);
            db.insert("notifications", null, nv);
        }
    }

    // ---------- Request Router ----------

    public synchronized String handleRequest(String method, String fullPath, String bodyJson, String token) {
        try {
            String path = fullPath;
            Map<String, String> query = new HashMap<>();
            int qIdx = fullPath.indexOf('?');
            if (qIdx >= 0) {
                path = fullPath.substring(0, qIdx);
                for (String pair : fullPath.substring(qIdx + 1).split("&")) {
                    int eq = pair.indexOf('=');
                    if (eq > 0) query.put(pair.substring(0, eq), android.net.Uri.decode(pair.substring(eq + 1)));
                }
            }
            JSONObject body = (bodyJson != null && !bodyJson.trim().isEmpty()) ? new JSONObject(bodyJson) : new JSONObject();

            if ("GET".equals(method) && "/api/health".equals(path)) return ok(new JSONObject().put("mode", "android-local-sqlite").put("app", "RentGuard"));
            if ("POST".equals(method) && "/api/auth/login".equals(path)) return handleLogin(body);
            if ("POST".equals(method) && "/api/auth/register".equals(path)) return handleRegister(body);
            if ("POST".equals(method) && "/api/auth/logout".equals(path)) {
                if (token != null && !token.isEmpty()) getWritableDatabase().delete("sessions", "token_hash=?", new String[]{SecurityUtils.sha256Hex(token)});
                return ok(new JSONObject());
            }
            if ("GET".equals(method) && "/api/auth/me".equals(path)) {
                JSONObject user = getUserByToken(token);
                if (user == null) return err(401, "Please sign in.");
                return ok(new JSONObject().put("user", user));
            }
            if ("POST".equals(method) && "/api/auth/change-password".equals(path)) return handleChangePassword(token, body);
            if ("GET".equals(method) && "/api/items".equals(path)) {
                boolean all = "1".equals(query.get("all"));
                if (all && requireOwner(token) == null) return err(403, "Owner access required.");
                return handleListItems(query.get("startDate"), query.get("endDate"), query.get("category"), query.get("q"), all);
            }
            Matcher mCal = Pattern.compile("^/api/items/(\\d+)/calendar$").matcher(path);
            if ("GET".equals(method) && mCal.matches()) return handleItemCalendar(Long.parseLong(mCal.group(1)), query.get("month"));
            if ("POST".equals(method) && "/api/items".equals(path)) {
                if (requireOwner(token) == null) return err(403, "Owner privileges required.");
                return handleSaveItem(null, body);
            }
            Matcher mItemPut = Pattern.compile("^/api/items/(\\d+)$").matcher(path);
            if ("PUT".equals(method) && mItemPut.matches()) {
                if (requireOwner(token) == null) return err(403, "Owner privileges required.");
                return handleSaveItem(Long.parseLong(mItemPut.group(1)), body);
            }
            if ("POST".equals(method) && "/api/bookings/check".equals(path)) return handleCheckAvailability(body);
            if ("POST".equals(method) && "/api/bookings".equals(path)) {
                JSONObject u = getUserByToken(token);
                if (u == null) return err(401, "Please sign in to book.");
                return handleCreateBooking(u, body);
            }
            if ("GET".equals(method) && "/api/bookings".equals(path)) {
                JSONObject u = getUserByToken(token);
                if (u == null) return err(401, "Please sign in.");
                return handleListBookings(u, query.get("status"), query.get("q"));
            }
            Matcher mPay = Pattern.compile("^/api/bookings/(\\d+)/payment$").matcher(path);
            if ("POST".equals(method) && mPay.matches()) {
                JSONObject u = requireOwner(token);
                if (u == null) return err(403, "Owner privileges required.");
                return handleRecordPayment(u, Long.parseLong(mPay.group(1)), body);
            }
            Matcher mOut = Pattern.compile("^/api/bookings/(\\d+)/checkout$").matcher(path);
            if ("POST".equals(method) && mOut.matches()) {
                if (requireOwner(token) == null) return err(403, "Owner privileges required.");
                return handleCheckout(Long.parseLong(mOut.group(1)));
            }
            Matcher mIn = Pattern.compile("^/api/bookings/(\\d+)/checkin$").matcher(path);
            if ("POST".equals(method) && mIn.matches()) {
                JSONObject u = requireOwner(token);
                if (u == null) return err(403, "Owner privileges required.");
                return handleCheckin(u, Long.parseLong(mIn.group(1)), body);
            }
            Matcher mCancel = Pattern.compile("^/api/bookings/(\\d+)/cancel$").matcher(path);
            if ("POST".equals(method) && mCancel.matches()) {
                JSONObject u = getUserByToken(token);
                if (u == null) return err(401, "Please sign in.");
                return handleCancel(u, Long.parseLong(mCancel.group(1)));
            }
            if ("GET".equals(method) && "/api/owner/customers".equals(path)) {
                if (requireOwner(token) == null) return err(403, "Owner privileges required.");
                return handleListCustomers();
            }
            if ("GET".equals(method) && "/api/owner/summary".equals(path)) {
                if (requireOwner(token) == null) return err(403, "Owner privileges required.");
                return handleOwnerSummary();
            }
            if ("GET".equals(method) && "/api/notifications".equals(path)) {
                if (requireOwner(token) == null) return err(403, "Owner privileges required.");
                return handleNotifications("1".equals(query.get("unread")));
            }
            if ("POST".equals(method) && "/api/notifications/read".equals(path)) {
                if (requireOwner(token) == null) return err(403, "Owner privileges required.");
                SQLiteDatabase db = getWritableDatabase();
                ContentValues cv = new ContentValues();
                cv.put("is_read", 1);
                if (body.optBoolean("all", false)) db.update("notifications", cv, "is_read=0", null);
                else if (body.has("notificationId")) db.update("notifications", cv, "id=?", new String[]{String.valueOf(body.getLong("notificationId"))});
                return ok(new JSONObject().put("unreadCount", countUnread(db)));
            }
            if ("/api/settings/webhook".equals(path)) {
                if (requireOwner(token) == null) return err(403, "Owner privileges required.");
                return ok(new JSONObject().put("ntfyTopic", "").put("webhookConfigured", false));
            }
            return err(404, "Endpoint not found: " + path);
        } catch (Exception e) {
            return err(400, e.getMessage() != null ? e.getMessage() : "Unexpected error.");
        }
    }

    private String ok(JSONObject obj) {
        try { obj.put("ok", true); return obj.toString(); } catch (Exception e) { return "{\"ok\":true}"; }
    }

    private String err(int status, String msg) {
        try { return new JSONObject().put("ok", false).put("status", status).put("error", msg).toString(); }
        catch (Exception e) { return "{\"ok\":false,\"error\":\"Error\"}"; }
    }

    // ---------- Auth ----------

    private String issueSession(SQLiteDatabase db, long userId) {
        String raw = SecurityUtils.randomToken();
        Calendar exp = Calendar.getInstance();
        exp.add(Calendar.DAY_OF_MONTH, 7);
        SimpleDateFormat sdf = new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.US);
        sdf.setTimeZone(TimeZone.getTimeZone("UTC"));
        ContentValues cv = new ContentValues();
        cv.put("token_hash", SecurityUtils.sha256Hex(raw));
        cv.put("user_id", userId);
        cv.put("created_at", utcNow());
        cv.put("expires_at", sdf.format(exp.getTime()));
        db.insert("sessions", null, cv);
        return raw;
    }

    private JSONObject getUserByToken(String token) {
        if (token == null || token.length() < 20) return null;
        try (Cursor c = getReadableDatabase().rawQuery(
                "SELECT u.id, u.username, u.name, u.email, u.phone, u.address, u.role, u.created_at " +
                        "FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token_hash=? AND s.expires_at>?",
                new String[]{SecurityUtils.sha256Hex(token), utcNow()})) {
            if (!c.moveToFirst()) return null;
            return new JSONObject()
                    .put("id", c.getLong(0))
                    .put("username", c.isNull(1) ? "" : c.getString(1))
                    .put("name", c.getString(2))
                    .put("email", c.getString(3))
                    .put("phone", c.getString(4))
                    .put("address", c.isNull(5) ? "" : c.getString(5))
                    .put("role", c.getString(6))
                    .put("createdAt", c.getString(7));
        } catch (Exception e) { return null; }
    }

    private JSONObject requireOwner(String token) {
        JSONObject u = getUserByToken(token);
        return (u != null && "owner".equals(u.optString("role"))) ? u : null;
    }

    private String handleLogin(JSONObject body) throws Exception {
        String ident = body.optString("identifier", body.optString("email", body.optString("username", "")))
                .trim().toLowerCase(Locale.US);
        while (ident.startsWith("@")) ident = ident.substring(1);
        String password = body.optString("password", "");
        SQLiteDatabase db = getWritableDatabase();
        try (Cursor c = db.rawQuery(
                "SELECT id, username, name, email, phone, address, role, password_hash, created_at " +
                        "FROM users WHERE LOWER(email)=? OR LOWER(username)=? LIMIT 1",
                new String[]{ident, ident})) {
            if (!c.moveToFirst() || !SecurityUtils.verifyPassword(password, c.getString(7))) {
                return err(401, "Invalid username/email or password.");
            }
            long uid = c.getLong(0);
            String token = issueSession(db, uid);
            JSONObject user = new JSONObject()
                    .put("id", uid)
                    .put("username", c.isNull(1) ? "" : c.getString(1))
                    .put("name", c.getString(2))
                    .put("email", c.getString(3))
                    .put("phone", c.getString(4))
                    .put("address", c.isNull(5) ? "" : c.getString(5))
                    .put("role", c.getString(6))
                    .put("createdAt", c.getString(8));
            return ok(new JSONObject().put("token", token).put("user", user));
        }
    }

    private String handleRegister(JSONObject body) throws Exception {
        String name = body.optString("name", "").trim();
        String email = body.optString("email", "").trim().toLowerCase(Locale.US);
        String username = normalizeUsername(body.optString("username", ""), email);
        String phone = body.optString("phone", "").trim();
        String address = body.optString("address", "").trim();
        String pw = body.optString("password", "");
        if (name.length() < 2) return err(400, "Full name must be at least 2 characters.");
        if (!email.contains("@")) return err(400, "Please enter a valid email address.");
        if (phone.length() < 7) return err(400, "Please enter a valid phone number.");
        if (pw.length() < 8) return err(400, "Password must be at least 8 characters.");

        SQLiteDatabase db = getWritableDatabase();
        if (existsUser(db, email)) return err(409, "Account already exists for this email.");
        try (Cursor c = db.rawQuery("SELECT id FROM users WHERE LOWER(username)=LOWER(?)", new String[]{username})) {
            if (c.moveToFirst()) return err(409, "Username '@" + username + "' is already taken.");
        }
        String now = utcNow();
        ContentValues cv = new ContentValues();
        cv.put("username", username);
        cv.put("name", name);
        cv.put("email", email);
        cv.put("phone", phone);
        cv.put("address", address);
        cv.put("role", "customer");
        cv.put("password_hash", SecurityUtils.hashPassword(pw));
        cv.put("created_at", now);
        long uid = db.insert("users", null, cv);
        String token = issueSession(db, uid);
        JSONObject user = new JSONObject().put("id", uid).put("username", username).put("name", name)
                .put("email", email).put("phone", phone).put("address", address).put("role", "customer").put("createdAt", now);
        return ok(new JSONObject().put("token", token).put("user", user));
    }

    private String handleChangePassword(String token, JSONObject body) throws Exception {
        JSONObject user = getUserByToken(token);
        if (user == null) return err(401, "Please sign in.");
        String cur = body.optString("currentPassword", "");
        String next = body.optString("newPassword", "");
        if (next.length() < 8) return err(400, "New password must be at least 8 characters.");
        SQLiteDatabase db = getWritableDatabase();
        try (Cursor c = db.rawQuery("SELECT password_hash FROM users WHERE id=?", new String[]{String.valueOf(user.getLong("id"))})) {
            if (!c.moveToFirst() || !SecurityUtils.verifyPassword(cur, c.getString(0))) return err(401, "Current password is incorrect.");
        }
        ContentValues cv = new ContentValues();
        cv.put("password_hash", SecurityUtils.hashPassword(next));
        db.update("users", cv, "id=?", new String[]{String.valueOf(user.getLong("id"))});
        db.delete("sessions", "user_id=?", new String[]{String.valueOf(user.getLong("id"))});
        return ok(new JSONObject().put("message", "Password updated."));
    }

    // ---------- Availability & Anti-Collision Core ----------

    private int computePeakBooked(SQLiteDatabase db, long itemId, String startDate, String endDate) throws Exception {
        List<String[]> rows = new ArrayList<>();
        try (Cursor c = db.rawQuery(
                "SELECT start_date, end_date, quantity FROM bookings " +
                        "WHERE item_id=? AND status IN ('CONFIRMED','CHECKED_OUT') AND start_date<=? AND end_date>=?",
                new String[]{String.valueOf(itemId), endDate, startDate})) {
            while (c.moveToNext()) rows.add(new String[]{c.getString(0), c.getString(1), String.valueOf(c.getInt(2))});
        }
        if (rows.isEmpty()) return 0;

        SimpleDateFormat sdf = new SimpleDateFormat("yyyy-MM-dd", Locale.US);
        Calendar cal = Calendar.getInstance();
        cal.setTime(sdf.parse(startDate));
        Date end = sdf.parse(endDate);
        int peak = 0;
        while (!cal.getTime().after(end)) {
            String ds = sdf.format(cal.getTime());
            int daySum = 0;
            for (String[] r : rows) {
                if (r[0].compareTo(ds) <= 0 && r[1].compareTo(ds) >= 0) daySum += Integer.parseInt(r[2]);
            }
            if (daySum > peak) peak = daySum;
            cal.add(Calendar.DAY_OF_MONTH, 1);
        }
        return peak;
    }

    private String handleListItems(String startDate, String endDate, String cat, String q, boolean includeInactive) throws Exception {
        SQLiteDatabase db = getReadableDatabase();
        StringBuilder sql = new StringBuilder("SELECT * FROM items WHERE 1=1");
        List<String> args = new ArrayList<>();
        if (!includeInactive) sql.append(" AND is_active=1");
        if (cat != null && !cat.isEmpty() && !"All".equalsIgnoreCase(cat)) {
            sql.append(" AND LOWER(category)=LOWER(?)");
            args.add(cat);
        }
        if (q != null && !q.trim().isEmpty()) {
            sql.append(" AND (name LIKE ? OR description LIKE ? OR specs LIKE ? OR sku LIKE ?)");
            String like = "%" + q.trim() + "%";
            args.add(like); args.add(like); args.add(like); args.add(like);
        }
        sql.append(" ORDER BY category ASC, name ASC");

        boolean hasDates = startDate != null && !startDate.isEmpty() && endDate != null && !endDate.isEmpty();
        JSONArray out = new JSONArray();
        try (Cursor c = db.rawQuery(sql.toString(), args.toArray(new String[0]))) {
            while (c.moveToNext()) {
                long id = c.getLong(c.getColumnIndexOrThrow("id"));
                int totalStock = c.getInt(c.getColumnIndexOrThrow("total_stock"));
                int booked = hasDates ? computePeakBooked(db, id, startDate, endDate) : 0;
                int avail = Math.max(0, totalStock - booked);
                out.put(new JSONObject()
                        .put("id", id)
                        .put("sku", c.getString(c.getColumnIndexOrThrow("sku")))
                        .put("name", c.getString(c.getColumnIndexOrThrow("name")))
                        .put("category", c.getString(c.getColumnIndexOrThrow("category")))
                        .put("dailyRate", c.getDouble(c.getColumnIndexOrThrow("daily_rate")))
                        .put("depositAmount", c.getDouble(c.getColumnIndexOrThrow("deposit_amount")))
                        .put("totalStock", totalStock)
                        .put("bookedQty", booked)
                        .put("availableQty", avail)
                        .put("isAvailable", avail > 0)
                        .put("description", c.getString(c.getColumnIndexOrThrow("description")))
                        .put("specs", c.getString(c.getColumnIndexOrThrow("specs")))
                        .put("conditionNote", c.getString(c.getColumnIndexOrThrow("condition_note")))
                        .put("iconKey", c.getString(c.getColumnIndexOrThrow("icon_key")))
                        .put("isActive", c.getInt(c.getColumnIndexOrThrow("is_active")) == 1));
            }
        }
        return ok(new JSONObject().put("items", out));
    }

    private String handleItemCalendar(long itemId, String monthStr) throws Exception {
        Calendar cal = Calendar.getInstance();
        int year, month;
        if (monthStr != null && monthStr.matches("^\\d{4}-\\d{2}$")) {
            year = Integer.parseInt(monthStr.substring(0, 4));
            month = Integer.parseInt(monthStr.substring(5, 7));
        } else {
            year = cal.get(Calendar.YEAR);
            month = cal.get(Calendar.MONTH) + 1;
        }
        cal.set(year, month - 1, 1);
        int maxDay = cal.getActualMaximum(Calendar.DAY_OF_MONTH);
        String first = String.format(Locale.US, "%04d-%02d-01", year, month);
        String last = String.format(Locale.US, "%04d-%02d-%02d", year, month, maxDay);

        SQLiteDatabase db = getReadableDatabase();
        String itemName; int totalStock;
        try (Cursor ic = db.rawQuery("SELECT name, total_stock FROM items WHERE id=?", new String[]{String.valueOf(itemId)})) {
            if (!ic.moveToFirst()) return err(404, "Item not found.");
            itemName = ic.getString(0); totalStock = ic.getInt(1);
        }
        List<String[]> rows = new ArrayList<>();
        try (Cursor bc = db.rawQuery(
                "SELECT start_date, end_date, quantity FROM bookings WHERE item_id=? AND status IN ('CONFIRMED','CHECKED_OUT') AND start_date<=? AND end_date>=?",
                new String[]{String.valueOf(itemId), last, first})) {
            while (bc.moveToNext()) rows.add(new String[]{bc.getString(0), bc.getString(1), String.valueOf(bc.getInt(2))});
        }
        JSONArray days = new JSONArray();
        for (int d = 1; d <= maxDay; d++) {
            String ds = String.format(Locale.US, "%04d-%02d-%02d", year, month, d);
            int booked = 0;
            for (String[] r : rows) if (r[0].compareTo(ds) <= 0 && r[1].compareTo(ds) >= 0) booked += Integer.parseInt(r[2]);
            int avail = Math.max(0, totalStock - booked);
            days.put(new JSONObject().put("date", ds).put("day", d).put("totalStock", totalStock)
                    .put("bookedQty", booked).put("availableQty", avail)
                    .put("status", avail == 0 ? "FULL" : (booked > 0 ? "LIMITED" : "OPEN")));
        }
        return ok(new JSONObject().put("itemId", itemId).put("itemName", itemName)
                .put("month", String.format(Locale.US, "%04d-%02d", year, month)).put("totalStock", totalStock).put("days", days));
    }

    private String handleSaveItem(Long itemId, JSONObject body) throws Exception {
        String name = body.optString("name", "").trim();
        if (name.length() < 2) return err(400, "Item name required.");
        String cat = body.optString("category", "Tools").trim();
        String sku = body.optString("sku", "").trim().toUpperCase(Locale.US);
        if (sku.isEmpty()) sku = cat.substring(0, Math.min(3, cat.length())).toUpperCase(Locale.US) + "-" + SecurityUtils.randomHex(2).toUpperCase(Locale.US);

        ContentValues cv = new ContentValues();
        cv.put("sku", sku); cv.put("name", name); cv.put("category", cat);
        cv.put("daily_rate", body.optDouble("dailyRate", 500));
        cv.put("deposit_amount", body.optDouble("depositAmount", 0));
        cv.put("total_stock", Math.max(1, body.optInt("totalStock", 1)));
        cv.put("description", body.optString("description", ""));
        cv.put("specs", body.optString("specs", ""));
        cv.put("icon_key", body.optString("iconKey", "tool"));
        cv.put("is_active", body.optBoolean("isActive", true) ? 1 : 0);

        SQLiteDatabase db = getWritableDatabase();
        if (itemId == null) {
            cv.put("created_at", utcNow());
            long newId = db.insertOrThrow("items", null, cv);
            return ok(new JSONObject().put("item", new JSONObject().put("id", newId).put("sku", sku).put("name", name)));
        }
        db.update("items", cv, "id=?", new String[]{String.valueOf(itemId)});
        return ok(new JSONObject().put("item", new JSONObject().put("id", itemId).put("sku", sku).put("name", name)));
    }

    private String handleCheckAvailability(JSONObject body) throws Exception {
        long itemId = body.getLong("itemId");
        int qty = Math.max(1, body.optInt("quantity", 1));
        String sDate = body.getString("startDate");
        String eDate = body.getString("endDate");
        long days = daysBetweenInclusive(sDate, eDate);
        if (days < 1) return err(400, "End date cannot be earlier than start date.");

        SQLiteDatabase db = getReadableDatabase();
        try (Cursor c = db.rawQuery("SELECT name, daily_rate, deposit_amount, total_stock FROM items WHERE id=? AND is_active=1",
                new String[]{String.valueOf(itemId)})) {
            if (!c.moveToFirst()) return err(404, "Item not found.");
            String name = c.getString(0); double rate = c.getDouble(1); int totalStock = c.getInt(3);
            int peak = computePeakBooked(db, itemId, sDate, eDate);
            int avail = Math.max(0, totalStock - peak);
            return ok(new JSONObject()
                    .put("itemId", itemId).put("itemName", name).put("startDate", sDate).put("endDate", eDate)
                    .put("daysCount", days).put("requestedQty", qty).put("totalStock", totalStock)
                    .put("bookedQty", peak).put("availableQty", avail).put("canBook", qty <= avail)
                    .put("dailyRate", rate).put("totalAmount", Math.round(rate * qty * days * 100.0) / 100.0));
        }
    }

    private String handleCreateBooking(JSONObject user, JSONObject body) throws Exception {
        long itemId = body.getLong("itemId");
        int qty = Math.max(1, body.optInt("quantity", 1));
        String sDate = body.getString("startDate");
        String eDate = body.getString("endDate");
        long days = daysBetweenInclusive(sDate, eDate);
        if (days < 1) return err(400, "End date must be on or after start date.");
        if (sDate.compareTo(todayIso(0)) < 0) return err(400, "Start date cannot be in the past.");

        String customerName = body.optString("customerName", user.optString("name")).trim();
        String customerUsername = normalizeUsername(body.optString("customerUsername", user.optString("username")), user.optString("email"));
        String customerPhone = body.optString("customerPhone", user.optString("phone")).trim();
        String altPhone = body.optString("alternatePhone", "").trim();
        String customerEmail = body.optString("customerEmail", user.optString("email")).trim();
        String customerAddress = body.optString("customerAddress", user.optString("address")).trim();
        String idProofType = body.optString("idProofType", "NONE").trim().toUpperCase(Locale.US);
        String idProofNumber = body.optString("idProofNumber", "").trim();
        String deliveryMode = body.optString("deliveryMode", "SELF_PICKUP").trim().toUpperCase(Locale.US);
        String deliveryAddress = body.optString("deliveryAddress", "").trim();
        String purpose = body.optString("eventPurpose", "").trim();
        String emergency = body.optString("emergencyContact", "").trim();
        String specialNotes = body.optString("specialNotes", "").trim();
        double advance = Math.max(0.0, body.optDouble("advanceAmount", 0.0));
        double deposit = Math.max(0.0, body.optDouble("depositCollected", 0.0));
        String method = body.optString("paymentMethod", advance > 0 ? "CASH" : "UNSPECIFIED").toUpperCase(Locale.US);
        String ref = body.optString("paymentRef", "").trim();
        String idemKey = body.optString("idempotencyKey", "").trim();

        SQLiteDatabase db = getWritableDatabase();
        db.beginTransaction();
        try {
            if (!idemKey.isEmpty()) {
                try (Cursor dc = db.rawQuery("SELECT id FROM bookings WHERE idempotency_key=? AND user_id=?",
                        new String[]{idemKey, String.valueOf(user.getLong("id"))})) {
                    if (dc.moveToFirst()) {
                        long existId = dc.getLong(0);
                        db.setTransactionSuccessful();
                        return ok(new JSONObject().put("booking", fetchBookingDetail(db, existId)).put("ownerNotified", false));
                    }
                }
            }
            String itemName; double rate; int totalStock;
            try (Cursor ic = db.rawQuery("SELECT name, daily_rate, total_stock FROM items WHERE id=? AND is_active=1",
                    new String[]{String.valueOf(itemId)})) {
                if (!ic.moveToFirst()) return err(404, "Selected item not found.");
                itemName = ic.getString(0); rate = ic.getDouble(1); totalStock = ic.getInt(2);
            }
            int peak = computePeakBooked(db, itemId, sDate, eDate);
            int avail = Math.max(0, totalStock - peak);
            if (qty > avail) {
                return err(409, "Booking blocked to prevent double-booking! Only " + avail + " of " + totalStock +
                        " '" + itemName + "' available from " + sDate + " to " + eDate + ".");
            }
            double total = Math.round(rate * qty * days * 100.0) / 100.0;
            if (advance > total) return err(400, "Advance cannot exceed total rental amount.");
            double balance = Math.round((total - advance) * 100.0) / 100.0;
            String pstatus = balance == 0 ? "PAID" : (advance > 0 ? "PARTIAL" : "UNPAID");
            String code = "TR-" + SecurityUtils.randomHex(3).toUpperCase(Locale.US);
            String now = utcNow();

            ContentValues cv = new ContentValues();
            cv.put("booking_code", code);
            if (!idemKey.isEmpty()) cv.put("idempotency_key", idemKey);
            cv.put("item_id", itemId);
            cv.put("user_id", user.getLong("id"));
            cv.put("customer_name", customerName);
            cv.put("customer_username", customerUsername);
            cv.put("customer_phone", customerPhone);
            cv.put("alternate_phone", altPhone);
            cv.put("customer_email", customerEmail);
            cv.put("customer_address", customerAddress);
            cv.put("id_proof_type", idProofType);
            cv.put("id_proof_number", idProofNumber);
            cv.put("delivery_mode", deliveryMode);
            cv.put("delivery_address", deliveryAddress);
            cv.put("event_purpose", purpose);
            cv.put("emergency_contact", emergency);
            cv.put("special_notes", specialNotes);
            cv.put("start_date", sDate);
            cv.put("end_date", eDate);
            cv.put("days_count", days);
            cv.put("quantity", qty);
            cv.put("daily_rate", rate);
            cv.put("total_amount", total);
            cv.put("advance_paid", advance);
            cv.put("deposit_collected", deposit);
            cv.put("deposit_status", deposit > 0 ? "HELD" : "PENDING");
            cv.put("balance_due", balance);
            cv.put("payment_status", pstatus);
            cv.put("status", "CONFIRMED");
            cv.put("created_at", now);
            cv.put("updated_at", now);
            long bid = db.insertOrThrow("bookings", null, cv);

            if (!customerAddress.isEmpty()) {
                db.execSQL("UPDATE users SET address=? WHERE id=? AND (address='' OR address IS NULL)",
                        new Object[]{customerAddress, user.getLong("id")});
            }
            if (advance > 0) {
                ContentValues pv = new ContentValues();
                pv.put("booking_id", bid); pv.put("amount", advance); pv.put("method", method);
                pv.put("reference", ref); pv.put("notes", "Advance recorded at booking");
                pv.put("recorded_by", user.getLong("id")); pv.put("recorded_at", now);
                db.insert("payments", null, pv);
            }
            String advLabel = advance > 0 ? ("₹" + (int) advance + " (" + method + ")") : "Not specified yet";
            String nTitle = "New Order: " + itemName + " (" + code + ")";
            String nMsg = customerName + " (@" + customerUsername + ", " + customerPhone + ") booked " + qty +
                    "× " + itemName + " (" + sDate + " to " + eDate + "). Advance: " + advLabel +
                    (deposit > 0 ? " | Deposit: ₹" + (int) deposit : "") + ".";
            ContentValues nv = new ContentValues();
            nv.put("booking_id", bid); nv.put("event_type", "NEW_BOOKING");
            nv.put("title", nTitle); nv.put("message", nMsg); nv.put("is_read", 0); nv.put("created_at", now);
            db.insert("notifications", null, nv);

            JSONObject detail = fetchBookingDetail(db, bid);
            db.setTransactionSuccessful();
            NotificationHelper.showOwnerAlert(appContext, nTitle, nMsg);
            return ok(new JSONObject().put("booking", detail).put("ownerNotified", true));
        } finally {
            db.endTransaction();
        }
    }

    private String colStr(Cursor c, String col) {
        int idx = c.getColumnIndex(col);
        return (idx < 0 || c.isNull(idx)) ? "" : c.getString(idx);
    }

    private double colDbl(Cursor c, String col) {
        int idx = c.getColumnIndex(col);
        return (idx < 0 || c.isNull(idx)) ? 0.0 : c.getDouble(idx);
    }

    private JSONObject fetchBookingDetail(SQLiteDatabase db, long bookingId) throws Exception {
        try (Cursor c = db.rawQuery(
                "SELECT b.*, i.name AS item_name, i.sku AS item_sku, i.category AS item_category, " +
                        "u.username AS user_username, u.email AS user_email " +
                        "FROM bookings b JOIN items i ON i.id=b.item_id JOIN users u ON u.id=b.user_id WHERE b.id=?",
                new String[]{String.valueOf(bookingId)})) {
            if (!c.moveToFirst()) throw new IllegalArgumentException("Booking not found.");
            String status = c.getString(c.getColumnIndexOrThrow("status"));
            String endDate = c.getString(c.getColumnIndexOrThrow("end_date"));
            boolean overdue = ("CONFIRMED".equals(status) || "CHECKED_OUT".equals(status)) && endDate.compareTo(todayIso(0)) < 0;
            double total = c.getDouble(c.getColumnIndexOrThrow("total_amount"));
            double late = c.getDouble(c.getColumnIndexOrThrow("late_fee"));
            double dmg = c.getDouble(c.getColumnIndexOrThrow("damage_fee"));
            String cUser = colStr(c, "customer_username");
            if (cUser.isEmpty()) cUser = colStr(c, "user_username");
            String cEmail = colStr(c, "customer_email");
            if (cEmail.isEmpty()) cEmail = colStr(c, "user_email");
            String idNum = colStr(c, "id_proof_number");

            JSONArray pays = new JSONArray();
            try (Cursor pc = db.rawQuery("SELECT amount, method, reference, notes, recorded_at FROM payments WHERE booking_id=? ORDER BY recorded_at ASC",
                    new String[]{String.valueOf(bookingId)})) {
                while (pc.moveToNext()) {
                    pays.put(new JSONObject().put("amount", pc.getDouble(0)).put("method", pc.getString(1))
                            .put("reference", pc.getString(2)).put("notes", pc.getString(3)).put("recordedAt", pc.getString(4)));
                }
            }
            return new JSONObject()
                    .put("id", bookingId)
                    .put("bookingCode", colStr(c, "booking_code"))
                    .put("itemId", c.getLong(c.getColumnIndexOrThrow("item_id")))
                    .put("itemName", colStr(c, "item_name"))
                    .put("itemSku", colStr(c, "item_sku"))
                    .put("customerName", colStr(c, "customer_name"))
                    .put("customerUsername", cUser)
                    .put("customerPhone", colStr(c, "customer_phone"))
                    .put("alternatePhone", colStr(c, "alternate_phone"))
                    .put("customerEmail", cEmail)
                    .put("customerAddress", colStr(c, "customer_address"))
                    .put("idProofType", colStr(c, "id_proof_type").isEmpty() ? "NONE" : colStr(c, "id_proof_type"))
                    .put("idProofNumber", idNum)
                    .put("idProofMasked", maskIdProof(idNum))
                    .put("deliveryMode", colStr(c, "delivery_mode").isEmpty() ? "SELF_PICKUP" : colStr(c, "delivery_mode"))
                    .put("deliveryAddress", colStr(c, "delivery_address"))
                    .put("eventPurpose", colStr(c, "event_purpose"))
                    .put("emergencyContact", colStr(c, "emergency_contact"))
                    .put("specialNotes", colStr(c, "special_notes"))
                    .put("startDate", colStr(c, "start_date"))
                    .put("endDate", endDate)
                    .put("daysCount", c.getInt(c.getColumnIndexOrThrow("days_count")))
                    .put("quantity", c.getInt(c.getColumnIndexOrThrow("quantity")))
                    .put("dailyRate", c.getDouble(c.getColumnIndexOrThrow("daily_rate")))
                    .put("totalAmount", total)
                    .put("lateFee", late)
                    .put("damageFee", dmg)
                    .put("grandTotal", total + late + dmg)
                    .put("advancePaid", c.getDouble(c.getColumnIndexOrThrow("advance_paid")))
                    .put("depositCollected", colDbl(c, "deposit_collected"))
                    .put("depositStatus", colStr(c, "deposit_status").isEmpty() ? "PENDING" : colStr(c, "deposit_status"))
                    .put("balanceDue", c.getDouble(c.getColumnIndexOrThrow("balance_due")))
                    .put("paymentStatus", colStr(c, "payment_status"))
                    .put("status", status)
                    .put("isOverdue", overdue)
                    .put("createdAt", colStr(c, "created_at"))
                    .put("returnedAt", colStr(c, "returned_at"))
                    .put("returnCondition", colStr(c, "return_condition"))
                    .put("returnNotes", colStr(c, "return_notes"))
                    .put("payments", pays);
        }
    }

    private String handleListBookings(JSONObject user, String status, String q) throws Exception {
        SQLiteDatabase db = getReadableDatabase();
        StringBuilder sql = new StringBuilder("SELECT b.id FROM bookings b JOIN items i ON i.id=b.item_id WHERE 1=1");
        List<String> args = new ArrayList<>();
        if (!"owner".equals(user.optString("role"))) {
            sql.append(" AND b.user_id=?");
            args.add(String.valueOf(user.getLong("id")));
        }
        if (status != null && !status.isEmpty() && !"ALL".equalsIgnoreCase(status)) {
            sql.append(" AND b.status=?");
            args.add(status.toUpperCase(Locale.US));
        }
        if (q != null && !q.trim().isEmpty()) {
            sql.append(" AND (b.booking_code LIKE ? OR b.customer_name LIKE ? OR b.customer_username LIKE ? OR b.customer_phone LIKE ? OR i.name LIKE ?)");
            String like = "%" + q.trim() + "%";
            args.add(like); args.add(like); args.add(like); args.add(like); args.add(like);
        }
        sql.append(" ORDER BY b.created_at DESC, b.id DESC");
        JSONArray list = new JSONArray();
        try (Cursor c = db.rawQuery(sql.toString(), args.toArray(new String[0]))) {
            while (c.moveToNext()) list.put(fetchBookingDetail(db, c.getLong(0)));
        }
        return ok(new JSONObject().put("bookings", list));
    }

    private String handleListCustomers() throws Exception {
        SQLiteDatabase db = getReadableDatabase();
        JSONArray arr = new JSONArray();
        try (Cursor c = db.rawQuery(
                "SELECT u.id, u.username, u.name, u.email, u.phone, u.address, " +
                        "COUNT(b.id), " +
                        "SUM(CASE WHEN b.status IN ('CONFIRMED','CHECKED_OUT') THEN 1 ELSE 0 END), " +
                        "COALESCE(SUM(CASE WHEN b.status!='CANCELLED' THEN b.advance_paid ELSE 0 END), 0), " +
                        "COALESCE(SUM(CASE WHEN b.status!='CANCELLED' THEN b.balance_due ELSE 0 END), 0), " +
                        "COALESCE(SUM(CASE WHEN b.deposit_status='HELD' THEN b.deposit_collected ELSE 0 END), 0) " +
                        "FROM users u LEFT JOIN bookings b ON b.user_id=u.id WHERE u.role='customer' " +
                        "GROUP BY u.id ORDER BY COUNT(b.id) DESC, u.name ASC", null)) {
            while (c.moveToNext()) {
                arr.put(new JSONObject()
                        .put("id", c.getLong(0))
                        .put("username", c.isNull(1) ? "" : c.getString(1))
                        .put("name", c.getString(2))
                        .put("email", c.getString(3))
                        .put("phone", c.getString(4))
                        .put("address", c.isNull(5) ? "" : c.getString(5))
                        .put("totalBookings", c.getInt(6))
                        .put("activeBookings", c.getInt(7))
                        .put("totalPaid", Math.round(c.getDouble(8) * 100.0) / 100.0)
                        .put("totalBalance", Math.round(c.getDouble(9) * 100.0) / 100.0)
                        .put("heldDeposit", Math.round(c.getDouble(10) * 100.0) / 100.0));
            }
        }
        return ok(new JSONObject().put("customers", arr));
    }

    private void recalcPayments(SQLiteDatabase db, long bid) {
        double grand = scalarDouble(db, "SELECT total_amount + late_fee + damage_fee FROM bookings WHERE id=" + bid);
        double paid = scalarDouble(db, "SELECT COALESCE(SUM(amount),0) FROM payments WHERE booking_id=" + bid);
        double balance = Math.max(0.0, Math.round((grand - paid) * 100.0) / 100.0);
        String pstatus = balance == 0 ? "PAID" : (paid > 0 ? "PARTIAL" : "UNPAID");
        ContentValues cv = new ContentValues();
        cv.put("advance_paid", Math.round(paid * 100.0) / 100.0);
        cv.put("balance_due", balance);
        cv.put("payment_status", pstatus);
        cv.put("updated_at", utcNow());
        db.update("bookings", cv, "id=?", new String[]{String.valueOf(bid)});
    }

    private String handleRecordPayment(JSONObject owner, long bid, JSONObject body) throws Exception {
        double amount = body.optDouble("amount", 0);
        if (amount <= 0) return err(400, "Payment amount must be greater than zero.");
        SQLiteDatabase db = getWritableDatabase();
        ContentValues pv = new ContentValues();
        pv.put("booking_id", bid); pv.put("amount", amount);
        pv.put("method", body.optString("method", "CASH").toUpperCase(Locale.US));
        pv.put("reference", body.optString("reference", ""));
        pv.put("notes", body.optString("notes", ""));
        pv.put("recorded_by", owner.getLong("id"));
        pv.put("recorded_at", utcNow());
        db.insert("payments", null, pv);
        recalcPayments(db, bid);
        return ok(new JSONObject().put("booking", fetchBookingDetail(db, bid)));
    }

    private String handleCheckout(long bid) throws Exception {
        SQLiteDatabase db = getWritableDatabase();
        ContentValues cv = new ContentValues();
        cv.put("status", "CHECKED_OUT"); cv.put("checked_out_at", utcNow()); cv.put("updated_at", utcNow());
        db.update("bookings", cv, "id=? AND status='CONFIRMED'", new String[]{String.valueOf(bid)});
        return ok(new JSONObject().put("booking", fetchBookingDetail(db, bid)));
    }

    private String handleCheckin(JSONObject owner, long bid, JSONObject body) throws Exception {
        SQLiteDatabase db = getWritableDatabase();
        String now = utcNow();
        String depStatus = body.optString("depositStatus", "").trim().toUpperCase(Locale.US);
        if (depStatus.isEmpty()) depStatus = body.optDouble("damageFee", 0) > 0 ? "DEDUCTED" : "REFUNDED";

        ContentValues cv = new ContentValues();
        cv.put("status", "RETURNED"); cv.put("returned_at", now);
        cv.put("return_condition", body.optString("condition", "GOOD").toUpperCase(Locale.US));
        cv.put("return_notes", body.optString("returnNotes", ""));
        cv.put("late_fee", Math.max(0.0, body.optDouble("lateFee", 0)));
        cv.put("damage_fee", Math.max(0.0, body.optDouble("damageFee", 0)));
        cv.put("deposit_status", depStatus);
        cv.put("updated_at", now);
        db.update("bookings", cv, "id=?", new String[]{String.valueOf(bid)});

        double settled = body.optDouble("settledAmount", 0);
        if (settled > 0) {
            ContentValues pv = new ContentValues();
            pv.put("booking_id", bid); pv.put("amount", settled);
            pv.put("method", body.optString("paymentMethod", "CASH").toUpperCase(Locale.US));
            pv.put("notes", "Final settlement at return check-in");
            pv.put("recorded_by", owner.getLong("id")); pv.put("recorded_at", now);
            db.insert("payments", null, pv);
        }
        recalcPayments(db, bid);
        NotificationHelper.showOwnerAlert(appContext, "Return Check-In Completed", "Deposit: " + depStatus + ". Stock released.");
        return ok(new JSONObject().put("booking", fetchBookingDetail(db, bid)));
    }

    private String handleCancel(JSONObject user, long bid) throws Exception {
        SQLiteDatabase db = getWritableDatabase();
        try (Cursor c = db.rawQuery("SELECT user_id, booking_code, customer_name, customer_username FROM bookings WHERE id=?",
                new String[]{String.valueOf(bid)})) {
            if (!c.moveToFirst()) return err(404, "Booking not found.");
            if (!"owner".equals(user.optString("role")) && c.getLong(0) != user.getLong("id")) return err(403, "Access denied.");
            ContentValues cv = new ContentValues();
            cv.put("status", "CANCELLED"); cv.put("updated_at", utcNow());
            db.update("bookings", cv, "id=?", new String[]{String.valueOf(bid)});
            ContentValues nv = new ContentValues();
            nv.put("booking_id", bid); nv.put("event_type", "BOOKING_CANCELLED");
            nv.put("title", "Cancelled: " + c.getString(1));
            nv.put("message", c.getString(2) + " (@" + c.getString(3) + ") cancelled booking. Dates are free again.");
            nv.put("is_read", 0); nv.put("created_at", utcNow());
            db.insert("notifications", null, nv);
            NotificationHelper.showOwnerAlert(appContext, "Cancelled: " + c.getString(1), "Dates are free again.");
        }
        return ok(new JSONObject().put("booking", fetchBookingDetail(db, bid)));
    }

    private int countUnread(SQLiteDatabase db) { return scalarInt(db, "SELECT COUNT(*) FROM notifications WHERE is_read=0"); }

    private String handleOwnerSummary() throws Exception {
        SQLiteDatabase db = getReadableDatabase();
        String today = todayIso(0);
        return ok(new JSONObject().put("summary", new JSONObject()
                .put("totalItems", scalarInt(db, "SELECT COUNT(*) FROM items WHERE is_active=1"))
                .put("totalUnits", scalarInt(db, "SELECT COALESCE(SUM(total_stock),0) FROM items WHERE is_active=1"))
                .put("totalCustomers", scalarInt(db, "SELECT COUNT(*) FROM users WHERE role='customer'"))
                .put("activeBookings", scalarInt(db, "SELECT COUNT(*) FROM bookings WHERE status IN ('CONFIRMED','CHECKED_OUT')"))
                .put("checkedOutCount", scalarInt(db, "SELECT COUNT(*) FROM bookings WHERE status='CHECKED_OUT'"))
                .put("overdueReturns", scalarInt(db, "SELECT COUNT(*) FROM bookings WHERE status IN ('CONFIRMED','CHECKED_OUT') AND end_date<'" + today + "'"))
                .put("advanceCollected", scalarDouble(db, "SELECT COALESCE(SUM(advance_paid),0) FROM bookings WHERE status!='CANCELLED'"))
                .put("pendingBalance", scalarDouble(db, "SELECT COALESCE(SUM(balance_due),0) FROM bookings WHERE status!='CANCELLED'"))
                .put("depositsHeld", scalarDouble(db, "SELECT COALESCE(SUM(deposit_collected),0) FROM bookings WHERE deposit_status='HELD' AND status!='CANCELLED'"))
                .put("unreadNotifications", countUnread(db))));
    }

    private int scalarInt(SQLiteDatabase db, String sql) {
        try (Cursor c = db.rawQuery(sql, null)) { return c.moveToFirst() ? c.getInt(0) : 0; }
    }

    private double scalarDouble(SQLiteDatabase db, String sql) {
        try (Cursor c = db.rawQuery(sql, null)) { return c.moveToFirst() ? c.getDouble(0) : 0.0; }
    }

    private String handleNotifications(boolean unreadOnly) throws Exception {
        SQLiteDatabase db = getReadableDatabase();
        String sql = unreadOnly ? "SELECT * FROM notifications WHERE is_read=0 ORDER BY id DESC LIMIT 50"
                : "SELECT * FROM notifications ORDER BY id DESC LIMIT 50";
        JSONArray list = new JSONArray();
        try (Cursor c = db.rawQuery(sql, null)) {
            while (c.moveToNext()) {
                list.put(new JSONObject()
                        .put("id", c.getLong(c.getColumnIndexOrThrow("id")))
                        .put("bookingId", c.getLong(c.getColumnIndexOrThrow("booking_id")))
                        .put("eventType", colStr(c, "event_type"))
                        .put("title", colStr(c, "title"))
                        .put("message", colStr(c, "message"))
                        .put("isRead", c.getInt(c.getColumnIndexOrThrow("is_read")) == 1)
                        .put("createdAt", colStr(c, "created_at")));
            }
        }
        return ok(new JSONObject().put("unreadCount", countUnread(db)).put("notifications", list));
    }
}
