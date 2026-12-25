"""SQLite storage, security helpers, and atomic anti-double-booking engine for RentGuard."""

from __future__ import annotations

import csv
import hashlib
import hmac
import io
import os
import re
import secrets
import sqlite3
import threading
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterator

PBKDF2_ITERATIONS = 120_000
ACTIVE_BOOKING_STATUSES = ("CONFIRMED", "CHECKED_OUT")
PAYMENT_METHODS = ("CASH", "UPI", "BANK_TRANSFER", "CARD", "OTHER", "UNSPECIFIED")
RETURN_CONDITIONS = ("GOOD", "MINOR_WEAR", "DAMAGED", "MISSING_PART")
ID_PROOF_TYPES = ("NONE", "AADHAAR", "DRIVING_LICENSE", "VOTER_ID", "PASSPORT", "COMPANY_ID")
DEPOSIT_STATUSES = ("PENDING", "HELD", "REFUNDED", "DEDUCTED")
DELIVERY_MODES = ("SELF_PICKUP", "SHOP_DELIVERY")
CATEGORIES = ("Tents", "Speakers", "Tools", "Lighting", "Power", "Furniture")
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
USERNAME_RE = re.compile(r"^[a-z0-9._\-]{3,32}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_INIT_LOCK = threading.Lock()


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def parse_iso_date(value: Any, field_name: str = "date") -> date:
    if not isinstance(value, str) or not DATE_RE.match(value.strip()):
        raise ValueError(f"Invalid {field_name}. Expected YYYY-MM-DD.")
    try:
        return datetime.strptime(value.strip(), "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValueError(f"Invalid calendar {field_name}: {value}.") from exc


def hash_password(password: str, salt_hex: str | None = None) -> str:
    if not salt_hex:
        salt_hex = secrets.token_hex(16)
    salt = bytes.fromhex(salt_hex)
    derived = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt_hex}${derived.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        algo, iter_str, salt_hex, expected_hex = stored_hash.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        iterations = int(iter_str)
        derived = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), iterations
        )
        return hmac.compare_digest(derived.hex(), expected_hex)
    except Exception:
        return False


def hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def clean_text(value: Any, max_len: int = 240) -> str:
    if value is None:
        return ""
    return str(value).strip()[:max_len]


def normalize_username(raw: Any, fallback_email: str = "") -> str:
    candidate = clean_text(raw, 40).lower().lstrip("@")
    if not candidate and fallback_email:
        candidate = fallback_email.split("@")[0].lower()
    candidate = re.sub(r"[^a-z0-9._\-]", ".", candidate)
    candidate = re.sub(r"\.+", ".", candidate).strip("._-")
    if len(candidate) < 3:
        candidate = f"user.{secrets.token_hex(2)}"
    return candidate[:32]


def safe_float(value: Any, default: float = 0.0, min_val: float = 0.0, max_val: float = 10_000_000.0) -> float:
    if value is None or value == "":
        return default
    try:
        num = round(float(value), 2)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid numeric value: {value}") from exc
    if num < min_val or num > max_val:
        raise ValueError(f"Value must be between {min_val} and {max_val}.")
    return num


def safe_int(value: Any, field_name: str = "value", min_val: int = 1, max_val: int = 10_000) -> int:
    if isinstance(value, bool):
        raise ValueError(f"Invalid integer for {field_name}.")
    try:
        num = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid integer for {field_name}.") from exc
    if num < min_val or num > max_val:
        raise ValueError(f"{field_name} must be between {min_val} and {max_val}.")
    return num


def mask_id_proof(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 4:
        return "*" * len(value)
    return "*" * (len(value) - 4) + value[-4:]


def csv_safe(val: Any) -> str:
    """Prevent CSV formula injection in Excel/Sheets."""
    s = str(val if val is not None else "")
    if s and s[0] in ("=", "+", "-", "@"):
        return "'" + s
    return s


SEED_ITEMS = [
    ("TNT-001", "20x20 Waterproof Canopy Tent", "Tents", 1500.0, 2000.0, 3,
     "Heavy-duty steel frame event tent suitable for weddings, stalls, and outdoor gatherings.",
     "20ft × 20ft • UV & Rain Resistant • Sidewalls included", "GOOD", "tent"),
    ("TNT-002", "10x10 Pop-Up Gazebo Tent", "Tents", 650.0, 1000.0, 5,
     "Quick-fold pop-up gazebo for exhibitions, birthday events, and market booths.",
     "10ft × 10ft • 5-min setup • Carry bag", "GOOD", "tent"),
    ("TNT-003", "30x40 Wedding Shamiyana Marquee", "Tents", 3500.0, 5000.0, 2,
     "Large ceremonial marquee tent with draped ceiling liner and heavy anchor stakes.",
     "30ft × 40ft • Fire-retardant fabric • Crew setup advised", "GOOD", "tent"),
    ("SPK-001", "JBL PartyBox 710 Speaker", "Speakers", 1200.0, 1500.0, 2,
     "High-output 800W Bluetooth party speaker with dynamic lights and bass boost.",
     "800W RMS • Splashproof • Mic/Guitar input", "GOOD", "speaker"),
    ("SPK-002", "Dual PA Sound System + 2 Mics", "Speakers", 2200.0, 3000.0, 2,
     "Complete stage PA setup with mixer, twin 15-inch tops, stands, and wireless mics.",
     "2000W Peak • 6-Channel Mixer • 2 Wireless Mics", "GOOD", "speaker"),
    ("SPK-003", "Cordless Collar & Handheld Mic Kit", "Speakers", 500.0, 750.0, 4,
     "Dual-channel UHF wireless microphone kit for speeches, stage anchors, and meetings.",
     "100m range • Receiver + 2 Mics • AA batteries", "GOOD", "speaker"),
    ("TLS-001", "Bosch Rotary Hammer Drill", "Tools", 450.0, 800.0, 4,
     "Heavy-duty SDS-Plus rotary hammer for concrete drilling, chiseling, and masonry.",
     "800W • 3 Modes • SDS-Plus Bit Set", "GOOD", "drill"),
    ("TLS-002", "High-Pressure Washer 180 Bar", "Tools", 700.0, 1200.0, 2,
     "Commercial electric pressure washer for driveways, vehicles, and construction cleanup.",
     "180 Bar • 2500W • 10m Reinforced Hose", "GOOD", "washer"),
    ("TLS-003", "Bosch Angle Grinder 850W", "Tools", 300.0, 500.0, 5,
     "Compact metal and tile angle grinder with guard, side handle, and cutting disc.",
     "850W • 100mm Disc • 12,000 RPM • Safety Guard", "GOOD", "tool"),
    ("TLS-004", "Concrete Vibrator Machine", "Tools", 850.0, 1500.0, 2,
     "Electric needle vibrator for dense slab, column, and beam concrete compaction.",
     "2 HP Motor • 40mm Needle • 4m Flexible Shaft", "GOOD", "tool"),
    ("TLS-005", "Aluminum Extension Ladder 24ft", "Tools", 400.0, 700.0, 3,
     "Lightweight industrial double-section ladder with anti-slip rubber shoes.",
     "24ft max height • 150 kg load • Locking rungs", "GOOD", "tool"),
    ("TLS-006", "Circular Wood Cutting Saw 1400W", "Tools", 550.0, 900.0, 3,
     "Precision handheld circular saw for plywood, shuttering planks, and carpentry.",
     "1400W • 185mm Carbide Blade • Bevel Guide", "GOOD", "drill"),
    ("PWR-001", "5 kVA Portable Petrol Generator", "Power", 1800.0, 3500.0, 2,
     "Silent-type backup generator for outdoor events, sound rigs, and power tools.",
     "5 kVA • 230V AC • 8-hr runtime", "GOOD", "power"),
    ("LGT-001", "LED Stage Par Light Kit (4 Units)", "Lighting", 800.0, 1000.0, 3,
     "RGBW DMX stage par lights with tripod stand and wireless remote controller.",
     "4×180W LED • Sound Active • DMX512", "GOOD", "light"),
    ("FRN-001", "Folding Banquet Chair Set (10 pcs)", "Furniture", 350.0, 500.0, 8,
     "Sturdy cushioned folding chairs bundled in sets of 10 for quick venue setup.",
     "Set of 10 • Steel Frame • Stackable", "GOOD", "chair"),
]


class RentalError(Exception):
    """Domain error mapped cleanly to HTTP responses."""

    def __init__(self, message: str, status: int = 400, code: str = "BAD_REQUEST", extra: dict[str, Any] | None = None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code
        self.extra = extra or {}


class RentalDatabase:
    def __init__(self, db_path: str):
        self.db_path = db_path
        parent = os.path.dirname(os.path.abspath(db_path))
        if parent and not os.path.exists(parent):
            os.makedirs(parent, exist_ok=True)
        self._write_lock = threading.RLock()
        self.init_schema_and_seed()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA busy_timeout = 10000")
        return conn

    @contextmanager
    def read_conn(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def write_tx(self) -> Iterator[sqlite3.Connection]:
        with self._write_lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                yield conn
                if conn.in_transaction:
                    conn.execute("COMMIT")
            except Exception:
                try:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
            finally:
                conn.close()

    def _ensure_column(self, conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
        cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def init_schema_and_seed(self) -> None:
        with _INIT_LOCK:
            with self.write_tx() as conn:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS users (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        username TEXT UNIQUE,
                        name TEXT NOT NULL,
                        email TEXT NOT NULL UNIQUE,
                        phone TEXT NOT NULL DEFAULT '',
                        address TEXT NOT NULL DEFAULT '',
                        role TEXT NOT NULL CHECK(role IN ('owner', 'customer')),
                        password_hash TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS sessions (
                        token_hash TEXT PRIMARY KEY,
                        user_id INTEGER NOT NULL,
                        created_at TEXT NOT NULL,
                        expires_at TEXT NOT NULL,
                        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                    );

                    CREATE TABLE IF NOT EXISTS items (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        sku TEXT NOT NULL UNIQUE,
                        name TEXT NOT NULL,
                        category TEXT NOT NULL,
                        daily_rate REAL NOT NULL,
                        deposit_amount REAL NOT NULL DEFAULT 0,
                        total_stock INTEGER NOT NULL CHECK(total_stock >= 1),
                        description TEXT NOT NULL DEFAULT '',
                        specs TEXT NOT NULL DEFAULT '',
                        condition_note TEXT NOT NULL DEFAULT 'GOOD',
                        icon_key TEXT NOT NULL DEFAULT 'tool',
                        is_active INTEGER NOT NULL DEFAULT 1,
                        created_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS bookings (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        booking_code TEXT NOT NULL UNIQUE,
                        idempotency_key TEXT UNIQUE,
                        item_id INTEGER NOT NULL,
                        user_id INTEGER NOT NULL,
                        customer_name TEXT NOT NULL,
                        customer_username TEXT NOT NULL DEFAULT '',
                        customer_phone TEXT NOT NULL,
                        alternate_phone TEXT NOT NULL DEFAULT '',
                        customer_email TEXT NOT NULL DEFAULT '',
                        customer_address TEXT NOT NULL DEFAULT '',
                        id_proof_type TEXT NOT NULL DEFAULT 'NONE',
                        id_proof_number TEXT NOT NULL DEFAULT '',
                        delivery_mode TEXT NOT NULL DEFAULT 'SELF_PICKUP',
                        delivery_address TEXT NOT NULL DEFAULT '',
                        event_purpose TEXT NOT NULL DEFAULT '',
                        emergency_contact TEXT NOT NULL DEFAULT '',
                        special_notes TEXT NOT NULL DEFAULT '',
                        start_date TEXT NOT NULL,
                        end_date TEXT NOT NULL,
                        days_count INTEGER NOT NULL,
                        quantity INTEGER NOT NULL CHECK(quantity >= 1),
                        daily_rate REAL NOT NULL,
                        total_amount REAL NOT NULL,
                        advance_paid REAL NOT NULL DEFAULT 0,
                        deposit_collected REAL NOT NULL DEFAULT 0,
                        deposit_status TEXT NOT NULL DEFAULT 'PENDING',
                        late_fee REAL NOT NULL DEFAULT 0,
                        damage_fee REAL NOT NULL DEFAULT 0,
                        balance_due REAL NOT NULL,
                        payment_status TEXT NOT NULL CHECK(payment_status IN ('UNPAID', 'PARTIAL', 'PAID')),
                        status TEXT NOT NULL CHECK(status IN ('CONFIRMED', 'CHECKED_OUT', 'RETURNED', 'CANCELLED')),
                        checked_out_at TEXT,
                        returned_at TEXT,
                        return_condition TEXT,
                        return_notes TEXT DEFAULT '',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        FOREIGN KEY (item_id) REFERENCES items(id),
                        FOREIGN KEY (user_id) REFERENCES users(id)
                    );

                    CREATE INDEX IF NOT EXISTS idx_bookings_item_dates
                        ON bookings(item_id, status, start_date, end_date);
                    CREATE INDEX IF NOT EXISTS idx_bookings_user
                        ON bookings(user_id, created_at);

                    CREATE TABLE IF NOT EXISTS payments (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        booking_id INTEGER NOT NULL,
                        amount REAL NOT NULL,
                        method TEXT NOT NULL,
                        reference TEXT NOT NULL DEFAULT '',
                        notes TEXT NOT NULL DEFAULT '',
                        recorded_by INTEGER,
                        recorded_at TEXT NOT NULL,
                        FOREIGN KEY (booking_id) REFERENCES bookings(id) ON DELETE CASCADE,
                        FOREIGN KEY (recorded_by) REFERENCES users(id)
                    );

                    CREATE TABLE IF NOT EXISTS notifications (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        booking_id INTEGER,
                        event_type TEXT NOT NULL,
                        title TEXT NOT NULL,
                        message TEXT NOT NULL,
                        is_read INTEGER NOT NULL DEFAULT 0,
                        created_at TEXT NOT NULL,
                        FOREIGN KEY (booking_id) REFERENCES bookings(id) ON DELETE SET NULL
                    );

                    CREATE TABLE IF NOT EXISTS app_settings (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL
                    );
                    """
                )
                # Safe migrations for pre-existing databases.
                self._ensure_column(conn, "users", "username", "TEXT")
                self._ensure_column(conn, "users", "address", "TEXT NOT NULL DEFAULT ''")
                self._ensure_column(conn, "bookings", "customer_username", "TEXT NOT NULL DEFAULT ''")
                self._ensure_column(conn, "bookings", "alternate_phone", "TEXT NOT NULL DEFAULT ''")
                self._ensure_column(conn, "bookings", "customer_email", "TEXT NOT NULL DEFAULT ''")
                self._ensure_column(conn, "bookings", "customer_address", "TEXT NOT NULL DEFAULT ''")
                self._ensure_column(conn, "bookings", "id_proof_type", "TEXT NOT NULL DEFAULT 'NONE'")
                self._ensure_column(conn, "bookings", "id_proof_number", "TEXT NOT NULL DEFAULT ''")
                self._ensure_column(conn, "bookings", "delivery_mode", "TEXT NOT NULL DEFAULT 'SELF_PICKUP'")
                self._ensure_column(conn, "bookings", "delivery_address", "TEXT NOT NULL DEFAULT ''")
                self._ensure_column(conn, "bookings", "emergency_contact", "TEXT NOT NULL DEFAULT ''")
                self._ensure_column(conn, "bookings", "special_notes", "TEXT NOT NULL DEFAULT ''")
                self._ensure_column(conn, "bookings", "deposit_collected", "REAL NOT NULL DEFAULT 0")
                self._ensure_column(conn, "bookings", "deposit_status", "TEXT NOT NULL DEFAULT 'PENDING'")

                self._seed_defaults(conn)

    def _seed_defaults(self, conn: sqlite3.Connection) -> None:
        now = utc_now_iso()
        owner_email = os.environ.get("RENTGUARD_OWNER_EMAIL", "owner@rentguard.local").strip().lower()
        owner_username = normalize_username(os.environ.get("RENTGUARD_OWNER_USERNAME", "owner"), owner_email)
        owner_password_env = os.environ.get("RENTGUARD_OWNER_PASSWORD", "").strip()
        demo_password_env = os.environ.get("RENTGUARD_DEMO_PASSWORD", "").strip()
        seed_demo_flag = os.environ.get("RENTGUARD_SEED_DEMO", "").strip().lower()
        sync_env_passwords = os.environ.get("RENTGUARD_SYNC_ENV_PASSWORDS", "1").strip().lower() not in ("0", "false", "no")

        # Require explicit RENTGUARD_DEMO_PASSWORD before seeding any demo customer accounts.
        # No weak default passwords are ever hardcoded into the backend.
        should_seed_demo = bool(demo_password_env) and seed_demo_flag not in ("0", "false", "no")

        existing_owner = conn.execute("SELECT id, username FROM users WHERE role = 'owner' LIMIT 1").fetchone()
        if not existing_owner:
            if not owner_password_env:
                owner_password_env = secrets.token_urlsafe(14)
                print(
                    "[SECURITY] RENTGUARD_OWNER_PASSWORD is not set! "
                    f"Generated one-time owner password for '{owner_email}' (@{owner_username}): {owner_password_env} "
                    "— set RENTGUARD_OWNER_PASSWORD in your environment variables!",
                    flush=True,
                )
            elif len(owner_password_env) < 8:
                raise RentalError("RENTGUARD_OWNER_PASSWORD must be at least 8 characters long.", status=500)
            conn.execute(
                """
                INSERT INTO users (username, name, email, phone, address, role, password_hash, created_at)
                VALUES (?, ?, ?, ?, ?, 'owner', ?, ?)
                """,
                (owner_username, "Shop Owner", owner_email, "+91 98765 00001", "Main Market Road, Shop #12",
                 hash_password(owner_password_env), now),
            )
        else:
            updates: list[str] = []
            params: list[Any] = []
            if not existing_owner["username"]:
                updates.append("username = ?")
                params.append(owner_username)
            if owner_password_env and sync_env_passwords:
                if len(owner_password_env) < 8:
                    raise RentalError("RENTGUARD_OWNER_PASSWORD must be at least 8 characters long.", status=500)
                updates.append("email = ?")
                params.append(owner_email)
                updates.append("username = ?")
                params.append(owner_username)
                updates.append("password_hash = ?")
                params.append(hash_password(owner_password_env))
            if updates:
                params.append(existing_owner["id"])
                conn.execute(f"UPDATE users SET {', '.join(updates)} WHERE id = ?", params)

        # Always ensure all 15 rental items exist by SKU (idempotent upsert-if-missing).
        for sku, name, cat, rate, dep, stock, desc, specs, cond, icon in SEED_ITEMS:
            exists = conn.execute("SELECT id FROM items WHERE sku = ?", (sku,)).fetchone()
            if not exists:
                conn.execute(
                    """
                    INSERT INTO items (sku, name, category, daily_rate, deposit_amount, total_stock,
                                       description, specs, condition_note, icon_key, is_active, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                    """,
                    (sku, name, cat, rate, dep, stock, desc, specs, cond, icon, now),
                )

        if not should_seed_demo:
            if not demo_password_env:
                print(
                    "[INFO] Demo customer accounts skipped (set RENTGUARD_DEMO_PASSWORD to seed demo customers).",
                    flush=True,
                )
            return

        if len(demo_password_env) < 8:
            raise RentalError("RENTGUARD_DEMO_PASSWORD must be at least 8 characters long.", status=500)

        seed_customers = [
            ("ravi.kumar", "Ravi Kumar", "customer@rentguard.local", "+91 98765 43210", "42 MG Road, Indiranagar, Bengaluru"),
            ("priya.sharma", "Priya Sharma", "priya@rentguard.local", "+91 98450 22114", "18 Lake View Residency, Jayanagar"),
            ("arjun.patel", "Arjun Patel", "arjun@rentguard.local", "+91 99001 77882", "Plot 7, Industrial Estate, Peenya"),
            ("meena.nair", "Meena Nair", "meena@rentguard.local", "+91 97412 66335", "105 Palm Grove Enclave, Whitefield"),
        ]
        for uname, name, email, phone, addr in seed_customers:
            row = conn.execute("SELECT id, username FROM users WHERE email = ?", (email,)).fetchone()
            if not row:
                conn.execute(
                    """
                    INSERT INTO users (username, name, email, phone, address, role, password_hash, created_at)
                    VALUES (?, ?, ?, ?, ?, 'customer', ?, ?)
                    """,
                    (uname, name, email, phone, addr, hash_password(demo_password_env), now),
                )
            else:
                if sync_env_passwords:
                    conn.execute(
                        "UPDATE users SET username = ?, password_hash = ? WHERE id = ?",
                        (uname, hash_password(demo_password_env), row["id"]),
                    )
                elif not row["username"]:
                    conn.execute("UPDATE users SET username = ? WHERE id = ?", (uname, row["id"]))

        booking_count = conn.execute("SELECT COUNT(*) FROM bookings").fetchone()[0]
        if booking_count == 0:
            today = date.today()
            sample_orders = [
                ("customer@rentguard.local", "TNT-001", (today + timedelta(days=1)).isoformat(), (today + timedelta(days=2)).isoformat(),
                 2, 2000.0, "UPI", "UPI-408299182", 4000.0, "HELD", "SHOP_DELIVERY", "Community Lawn, Sector 4",
                 "Outdoor Reception", "AADHAAR", "4455-8821-3349", "+91 98765 43299", "Suresh (Site Mgr) +91 98111 22334",
                 "Include 4 sidewall curtains & rope ties.", "CONFIRMED"),
                ("priya@rentguard.local", "SPK-001", (today + timedelta(days=3)).isoformat(), (today + timedelta(days=4)).isoformat(),
                 2, 1500.0, "UPI", "UPI-772100451", 3000.0, "HELD", "SELF_PICKUP", "",
                 "Rooftop Birthday Party", "DRIVING_LICENSE", "KA01-2021-88412", "+91 98450 22199", "Rohan +91 98450 99001",
                 "2 power cords + aux cable checked.", "CONFIRMED"),
                ("arjun@rentguard.local", "TLS-004", today.isoformat(), (today + timedelta(days=2)).isoformat(),
                 1, 0.0, "UNSPECIFIED", "", 1500.0, "HELD", "SELF_PICKUP", "Site B, Hebbal Flyover Rd",
                 "Column Concrete Casting", "COMPANY_ID", "ARJ-BLD-209", "+91 99001 77800", "Foreman Raju +91 99001 11223",
                 "Verified motor shaft & 40mm needle before handover.", "CHECKED_OUT"),
                ("meena@rentguard.local", "LGT-001", (today - timedelta(days=4)).isoformat(), (today - timedelta(days=2)).isoformat(),
                 1, 2400.0, "CASH", "RCP-901", 1000.0, "REFUNDED", "SHOP_DELIVERY", "105 Palm Grove Clubhouse",
                 "Cultural Stage Event", "VOTER_ID", "KRT-5521094", "", "",
                 "All 4 LED pars, tripod stand & DMX remote included.", "RETURNED"),
            ]
            for (email, sku, s_d, e_d, qty, adv, method, ref, dep_col, dep_st, d_mode, d_addr,
                 purpose, id_type, id_num, alt_ph, emerg, notes, status) in sample_orders:
                u = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
                it = conn.execute("SELECT * FROM items WHERE sku = ?", (sku,)).fetchone()
                if u and it:
                    self._insert_seed_booking(
                        conn, it, u, s_d, e_d, qty, adv, method, ref, dep_col, dep_st,
                        d_mode, d_addr, purpose, id_type, id_num, alt_ph, emerg, notes, status, now
                    )

    def _insert_seed_booking(
        self, conn: sqlite3.Connection, item: sqlite3.Row, user: sqlite3.Row,
        start_s: str, end_s: str, qty: int, advance: float, method: str, ref: str,
        dep_col: float, dep_st: str, d_mode: str, d_addr: str, purpose: str,
        id_type: str, id_num: str, alt_ph: str, emerg: str, notes: str, status: str, now: str
    ) -> int:
        days = (parse_iso_date(end_s) - parse_iso_date(start_s)).days + 1
        rate = float(item["daily_rate"])
        total = round(rate * qty * days, 2)
        balance = round(max(0.0, total - advance), 2)
        pay_status = "PAID" if balance == 0 else ("PARTIAL" if advance > 0 else "UNPAID")
        code = f"TR-{secrets.token_hex(3).upper()}"
        cur = conn.execute(
            """
            INSERT INTO bookings (
                booking_code, idempotency_key, item_id, user_id,
                customer_name, customer_username, customer_phone, alternate_phone, customer_email, customer_address,
                id_proof_type, id_proof_number, delivery_mode, delivery_address,
                event_purpose, emergency_contact, special_notes,
                start_date, end_date, days_count, quantity, daily_rate, total_amount,
                advance_paid, deposit_collected, deposit_status, balance_due,
                payment_status, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                code, f"seed-{code}", item["id"], user["id"],
                user["name"], user["username"] or "", user["phone"], alt_ph, user["email"], user["address"] or "",
                id_type, id_num, d_mode, d_addr, purpose, emerg, notes,
                start_s, end_s, days, qty, rate, total,
                advance, dep_col, dep_st, balance, pay_status, status, now, now
            ),
        )
        bid = int(cur.lastrowid)
        if advance > 0:
            conn.execute(
                """
                INSERT INTO payments (booking_id, amount, method, reference, notes, recorded_by, recorded_at)
                VALUES (?, ?, ?, ?, 'Advance payment record', ?, ?)
                """,
                (bid, advance, method, ref, user["id"], now),
            )
        if status == "CHECKED_OUT":
            conn.execute("UPDATE bookings SET checked_out_at = ? WHERE id = ?", (now, bid))
        if status == "RETURNED":
            conn.execute(
                "UPDATE bookings SET checked_out_at = ?, returned_at = ?, return_condition = 'GOOD', return_notes = 'All lights & cables verified. Deposit refunded.' WHERE id = ?",
                (now, now, bid),
            )
        if status in ("CONFIRMED", "CHECKED_OUT"):
            conn.execute(
                """
                INSERT INTO notifications (booking_id, event_type, title, message, is_read, created_at)
                VALUES (?, 'NEW_BOOKING', ?, ?, 0, ?)
                """,
                (bid, f"Order {code} • {user['name']} (@{user['username']})",
                 f"{qty}× {item['name']} for {start_s} to {end_s}. Total ₹{total:.0f} | Advance ₹{advance:.0f} | Deposit ₹{dep_col:.0f}.", now),
            )
        return bid

    # ---------- Auth ----------

    def _public_user(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "username": row["username"] or "",
            "name": row["name"],
            "email": row["email"],
            "phone": row["phone"],
            "address": row["address"] if "address" in row.keys() else "",
            "role": row["role"],
            "createdAt": row["created_at"],
        }

    def _issue_session(self, conn: sqlite3.Connection, user_id: int) -> str:
        raw_token = secrets.token_urlsafe(32)
        now = datetime.now(timezone.utc)
        expires = now + timedelta(days=7)
        conn.execute(
            "INSERT INTO sessions (token_hash, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
            (hash_token(raw_token), user_id, now.replace(microsecond=0).isoformat(), expires.replace(microsecond=0).isoformat()),
        )
        return raw_token

    def register_customer(self, payload: dict[str, Any]) -> dict[str, Any]:
        name = clean_text(payload.get("name"), 80)
        email = clean_text(payload.get("email"), 120).lower()
        username = normalize_username(payload.get("username"), email)
        phone = clean_text(payload.get("phone"), 24)
        address = clean_text(payload.get("address"), 240)
        password = str(payload.get("password") or "")

        if len(name) < 2:
            raise RentalError("Full name must be at least 2 characters.")
        if not USERNAME_RE.match(username):
            raise RentalError("Username must be 3–32 characters (letters, numbers, dot, underscore, hyphen).")
        if not EMAIL_RE.match(email):
            raise RentalError("Please enter a valid email address.")
        if len(phone) < 7:
            raise RentalError("Please enter a valid phone number.")
        if len(password) < 8:
            raise RentalError("Password must be at least 8 characters long.")

        now = utc_now_iso()
        with self.write_tx() as conn:
            if conn.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone():
                raise RentalError("An account with this email already exists.", status=409, code="EMAIL_EXISTS")
            if conn.execute("SELECT id FROM users WHERE LOWER(username) = LOWER(?)", (username,)).fetchone():
                raise RentalError(f"Username '@{username}' is already taken.", status=409, code="USERNAME_EXISTS")
            cur = conn.execute(
                """
                INSERT INTO users (username, name, email, phone, address, role, password_hash, created_at)
                VALUES (?, ?, ?, ?, ?, 'customer', ?, ?)
                """,
                (username, name, email, phone, address, hash_password(password), now),
            )
            uid = int(cur.lastrowid)
            token = self._issue_session(conn, uid)
            user_row = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
            return {"token": token, "user": self._public_user(user_row)}

    def login(self, payload: dict[str, Any]) -> dict[str, Any]:
        # Accept either email OR username in "email" / "identifier" / "username".
        identifier = clean_text(payload.get("identifier") or payload.get("email") or payload.get("username"), 120).lower().lstrip("@")
        password = str(payload.get("password") or "")
        if not identifier or not password:
            raise RentalError("Username/email and password are required.", status=400)

        with self.write_tx() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE LOWER(email) = ? OR LOWER(username) = ? LIMIT 1",
                (identifier, identifier),
            ).fetchone()
            if not row or not verify_password(password, row["password_hash"]):
                raise RentalError("Invalid username/email or password.", status=401, code="INVALID_CREDENTIALS")
            token = self._issue_session(conn, row["id"])
            return {"token": token, "user": self._public_user(row)}

    def get_user_by_token(self, raw_token: str | None) -> dict[str, Any] | None:
        if not raw_token or len(raw_token) < 20:
            return None
        th = hash_token(raw_token)
        now = utc_now_iso()
        with self.read_conn() as conn:
            row = conn.execute(
                """
                SELECT u.* FROM sessions s
                JOIN users u ON u.id = s.user_id
                WHERE s.token_hash = ? AND s.expires_at > ?
                """,
                (th, now),
            ).fetchone()
            return self._public_user(row) if row else None

    def logout(self, raw_token: str | None) -> None:
        if not raw_token:
            return
        with self.write_tx() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (hash_token(raw_token),))

    def change_password(self, user_id: int, current_pw: str, new_pw: str) -> None:
        if len(new_pw) < 8:
            raise RentalError("New password must be at least 8 characters long.")
        with self.write_tx() as conn:
            row = conn.execute("SELECT password_hash FROM users WHERE id = ?", (user_id,)).fetchone()
            if not row or not verify_password(current_pw, row["password_hash"]):
                raise RentalError("Current password is incorrect.", status=401)
            conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(new_pw), user_id))
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))

    # ---------- Inventory & Date-Wise Availability ----------

    def _compute_peak_booked(
        self, conn: sqlite3.Connection, item_id: int, start_d: date, end_d: date, exclude_booking_id: int | None = None
    ) -> tuple[int, list[dict[str, Any]]]:
        params: list[Any] = [item_id, end_d.isoformat(), start_d.isoformat()]
        excl_sql = ""
        if exclude_booking_id is not None:
            excl_sql = " AND id != ?"
            params.append(exclude_booking_id)

        rows = conn.execute(
            f"""
            SELECT id, booking_code, start_date, end_date, quantity, status
            FROM bookings
            WHERE item_id = ?
              AND status IN ('CONFIRMED', 'CHECKED_OUT')
              AND start_date <= ?
              AND end_date >= ?
              {excl_sql}
            ORDER BY start_date ASC
            """,
            params,
        ).fetchall()

        if not rows:
            return 0, []

        day_usage: dict[str, int] = {}
        cur = start_d
        while cur <= end_d:
            ds = cur.isoformat()
            day_usage[ds] = sum(int(r["quantity"]) for r in rows if r["start_date"] <= ds <= r["end_date"])
            cur += timedelta(days=1)

        peak = max(day_usage.values()) if day_usage else 0
        conflicts = [
            {
                "bookingCode": r["booking_code"],
                "startDate": r["start_date"],
                "endDate": r["end_date"],
                "quantity": int(r["quantity"]),
                "status": r["status"],
            }
            for r in rows
        ]
        return peak, conflicts

    def _format_item(
        self, conn: sqlite3.Connection, row: sqlite3.Row, start_d: date | None, end_d: date | None
    ) -> dict[str, Any]:
        total_stock = int(row["total_stock"])
        data = {
            "id": row["id"],
            "sku": row["sku"],
            "name": row["name"],
            "category": row["category"],
            "dailyRate": float(row["daily_rate"]),
            "depositAmount": float(row["deposit_amount"]),
            "totalStock": total_stock,
            "description": row["description"],
            "specs": row["specs"],
            "conditionNote": row["condition_note"],
            "iconKey": row["icon_key"],
            "isActive": bool(row["is_active"]),
        }
        if start_d and end_d:
            peak, conflicts = self._compute_peak_booked(conn, row["id"], start_d, end_d)
            avail = max(0, total_stock - peak)
            data.update(
                {
                    "startDate": start_d.isoformat(),
                    "endDate": end_d.isoformat(),
                    "daysCount": (end_d - start_d).days + 1,
                    "bookedQty": peak,
                    "availableQty": avail,
                    "isAvailable": avail > 0,
                    "conflictCount": len(conflicts),
                }
            )
        else:
            data.update({"bookedQty": 0, "availableQty": total_stock, "isAvailable": total_stock > 0})
        return data

    def list_items(
        self, start_date_s: str | None = None, end_date_s: str | None = None,
        category: str | None = None, query: str | None = None, include_inactive: bool = False,
    ) -> list[dict[str, Any]]:
        start_d: date | None = None
        end_d: date | None = None
        if start_date_s or end_date_s:
            if not (start_date_s and end_date_s):
                raise RentalError("Provide both startDate and endDate to check availability.")
            start_d = parse_iso_date(start_date_s, "startDate")
            end_d = parse_iso_date(end_date_s, "endDate")
            if end_d < start_d:
                raise RentalError("End date cannot be earlier than start date.")
            if (end_d - start_d).days > 180:
                raise RentalError("Date range cannot exceed 180 days.")

        sql = "SELECT * FROM items WHERE 1=1"
        params: list[Any] = []
        if not include_inactive:
            sql += " AND is_active = 1"
        if category and category.lower() != "all":
            sql += " AND LOWER(category) = LOWER(?)"
            params.append(clean_text(category, 40))
        if query:
            q = f"%{clean_text(query, 80)}%"
            sql += " AND (name LIKE ? OR description LIKE ? OR specs LIKE ? OR sku LIKE ?)"
            params.extend([q, q, q, q])
        sql += " ORDER BY category ASC, name ASC"

        with self.read_conn() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [self._format_item(conn, r, start_d, end_d) for r in rows]

    def get_item_calendar(self, item_id: int, month_str: str | None = None) -> dict[str, Any]:
        if month_str:
            if not re.match(r"^\d{4}-\d{2}$", month_str):
                raise RentalError("Month must be in YYYY-MM format.")
            year, month = map(int, month_str.split("-"))
            if not (1 <= month <= 12):
                raise RentalError("Invalid month value.")
        else:
            today = date.today()
            year, month = today.year, today.month

        first_day = date(year, month, 1)
        next_month = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
        last_day = next_month - timedelta(days=1)

        with self.read_conn() as conn:
            item = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
            if not item:
                raise RentalError("Item not found.", status=404, code="NOT_FOUND")
            total_stock = int(item["total_stock"])
            rows = conn.execute(
                """
                SELECT start_date, end_date, quantity
                FROM bookings
                WHERE item_id = ?
                  AND status IN ('CONFIRMED', 'CHECKED_OUT')
                  AND start_date <= ?
                  AND end_date >= ?
                """,
                (item_id, last_day.isoformat(), first_day.isoformat()),
            ).fetchall()

            days = []
            cur = first_day
            while cur <= last_day:
                ds = cur.isoformat()
                booked = sum(int(r["quantity"]) for r in rows if r["start_date"] <= ds <= r["end_date"])
                avail = max(0, total_stock - booked)
                status = "FULL" if avail == 0 else ("LIMITED" if booked > 0 else "OPEN")
                days.append({
                    "date": ds, "day": cur.day, "totalStock": total_stock,
                    "bookedQty": booked, "availableQty": avail, "status": status,
                })
                cur += timedelta(days=1)

            return {
                "itemId": item["id"], "itemName": item["name"],
                "month": f"{year:04d}-{month:02d}", "totalStock": total_stock, "days": days,
            }

    def save_item(self, payload: dict[str, Any], item_id: int | None = None) -> dict[str, Any]:
        name = clean_text(payload.get("name"), 120)
        category = clean_text(payload.get("category"), 40) or "Tools"
        sku = clean_text(payload.get("sku"), 30).upper()
        description = clean_text(payload.get("description"), 500)
        specs = clean_text(payload.get("specs"), 200)
        condition_note = clean_text(payload.get("conditionNote"), 60) or "GOOD"
        icon_key = clean_text(payload.get("iconKey"), 20) or "tool"
        daily_rate = safe_float(payload.get("dailyRate"), min_val=1.0, max_val=1_000_000.0)
        deposit_amount = safe_float(payload.get("depositAmount"), default=0.0, min_val=0.0, max_val=5_000_000.0)
        total_stock = safe_int(payload.get("totalStock"), "totalStock", min_val=1, max_val=500)
        is_active = 1 if payload.get("isActive", True) else 0

        if len(name) < 2:
            raise RentalError("Item name is required.")
        if not sku:
            sku = f"{category[:3].upper()}-{secrets.token_hex(2).upper()}"

        now = utc_now_iso()
        with self.write_tx() as conn:
            if item_id is None:
                try:
                    cur = conn.execute(
                        """
                        INSERT INTO items (sku, name, category, daily_rate, deposit_amount, total_stock,
                                           description, specs, condition_note, icon_key, is_active, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (sku, name, category, daily_rate, deposit_amount, total_stock,
                         description, specs, condition_note, icon_key, is_active, now),
                    )
                    new_id = int(cur.lastrowid)
                except sqlite3.IntegrityError as exc:
                    raise RentalError(f"SKU '{sku}' already exists.", status=409) from exc
                row = conn.execute("SELECT * FROM items WHERE id = ?", (new_id,)).fetchone()
                return self._format_item(conn, row, None, None)

            existing = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
            if not existing:
                raise RentalError("Item not found.", status=404)
            today_s = date.today().isoformat()
            future_peak = conn.execute(
                """
                SELECT COALESCE(MAX(quantity), 0) FROM bookings
                WHERE item_id = ? AND status IN ('CONFIRMED', 'CHECKED_OUT') AND end_date >= ?
                """,
                (item_id, today_s),
            ).fetchone()[0]
            if total_stock < int(future_peak):
                raise RentalError(
                    f"Cannot reduce stock to {total_stock}; active bookings already use at least {future_peak} unit(s).",
                    status=409,
                )
            try:
                conn.execute(
                    """
                    UPDATE items
                    SET sku = ?, name = ?, category = ?, daily_rate = ?, deposit_amount = ?,
                        total_stock = ?, description = ?, specs = ?, condition_note = ?,
                        icon_key = ?, is_active = ?
                    WHERE id = ?
                    """,
                    (sku, name, category, daily_rate, deposit_amount, total_stock,
                     description, specs, condition_note, icon_key, is_active, item_id),
                )
            except sqlite3.IntegrityError as exc:
                raise RentalError(f"SKU '{sku}' is already used by another item.", status=409) from exc
            row = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
            return self._format_item(conn, row, None, None)

    # ---------- Bookings (Collision-Proof + Advanced Customer Data) ----------

    def check_availability(self, payload: dict[str, Any]) -> dict[str, Any]:
        item_id = safe_int(payload.get("itemId"), "itemId", 1, 1_000_000)
        qty = safe_int(payload.get("quantity", 1), "quantity", 1, 500)
        start_d = parse_iso_date(payload.get("startDate"), "startDate")
        end_d = parse_iso_date(payload.get("endDate"), "endDate")
        if end_d < start_d:
            raise RentalError("End date must be on or after start date.")
        if (end_d - start_d).days > 180:
            raise RentalError("Maximum rental span is 180 days.")

        with self.read_conn() as conn:
            item = conn.execute("SELECT * FROM items WHERE id = ? AND is_active = 1", (item_id,)).fetchone()
            if not item:
                raise RentalError("Item not found.", status=404)
            peak, conflicts = self._compute_peak_booked(conn, item_id, start_d, end_d)
            total_stock = int(item["total_stock"])
            avail = max(0, total_stock - peak)
            days = (end_d - start_d).days + 1
            total_amount = round(float(item["daily_rate"]) * qty * days, 2)
            return {
                "itemId": item["id"], "itemName": item["name"],
                "startDate": start_d.isoformat(), "endDate": end_d.isoformat(),
                "daysCount": days, "requestedQty": qty, "totalStock": total_stock,
                "bookedQty": peak, "availableQty": avail, "canBook": qty <= avail,
                "dailyRate": float(item["daily_rate"]),
                "suggestedDeposit": round(float(item["deposit_amount"]) * qty, 2),
                "totalAmount": total_amount, "conflicts": conflicts,
            }

    def create_booking(self, user: dict[str, Any], payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
        item_id = safe_int(payload.get("itemId"), "itemId", 1, 1_000_000)
        qty = safe_int(payload.get("quantity", 1), "quantity", 1, 500)
        start_d = parse_iso_date(payload.get("startDate"), "startDate")
        end_d = parse_iso_date(payload.get("endDate"), "endDate")

        if end_d < start_d:
            raise RentalError("End date must be on or after start date.")
        if start_d < date.today():
            raise RentalError("Start date cannot be in the past.")
        if (end_d - start_d).days > 180:
            raise RentalError("Maximum rental span is 180 days.")

        customer_name = clean_text(payload.get("customerName") or user["name"], 80)
        customer_username = normalize_username(payload.get("customerUsername") or user.get("username", ""), user.get("email", ""))
        customer_phone = clean_text(payload.get("customerPhone") or user.get("phone", ""), 24)
        alternate_phone = clean_text(payload.get("alternatePhone"), 24)
        customer_email = clean_text(payload.get("customerEmail") or user.get("email", ""), 120)
        customer_address = clean_text(payload.get("customerAddress") or user.get("address", ""), 280)
        id_proof_type = clean_text(payload.get("idProofType"), 30).upper() or "NONE"
        if id_proof_type not in ID_PROOF_TYPES:
            id_proof_type = "NONE"
        id_proof_number = clean_text(payload.get("idProofNumber"), 40)
        delivery_mode = clean_text(payload.get("deliveryMode"), 24).upper() or "SELF_PICKUP"
        if delivery_mode not in DELIVERY_MODES:
            delivery_mode = "SELF_PICKUP"
        delivery_address = clean_text(payload.get("deliveryAddress"), 280)
        event_purpose = clean_text(payload.get("eventPurpose"), 200)
        emergency_contact = clean_text(payload.get("emergencyContact"), 120)
        special_notes = clean_text(payload.get("specialNotes"), 400)

        advance_amount = safe_float(payload.get("advanceAmount"), default=0.0, min_val=0.0)
        deposit_collected = safe_float(payload.get("depositCollected"), default=0.0, min_val=0.0)
        deposit_status = "HELD" if deposit_collected > 0 else "PENDING"
        payment_method = clean_text(payload.get("paymentMethod"), 24).upper() or ("UNSPECIFIED" if advance_amount == 0 else "CASH")
        if payment_method not in PAYMENT_METHODS:
            payment_method = "OTHER"
        payment_ref = clean_text(payload.get("paymentRef"), 80)
        idempotency_key = clean_text(payload.get("idempotencyKey"), 80) or None

        if len(customer_name) < 2:
            raise RentalError("Ordered person's name is required.")
        if len(customer_phone) < 7:
            raise RentalError("Valid mobile number is required so the owner can coordinate pickup/delivery.")

        now = utc_now_iso()
        with self.write_tx() as conn:
            if idempotency_key:
                dup = conn.execute(
                    "SELECT id FROM bookings WHERE idempotency_key = ? AND user_id = ?",
                    (idempotency_key, user["id"]),
                ).fetchone()
                if dup:
                    return self._fetch_booking_detail(conn, int(dup["id"])), None

            item = conn.execute("SELECT * FROM items WHERE id = ? AND is_active = 1", (item_id,)).fetchone()
            if not item:
                raise RentalError("Selected item is not available.", status=404)

            peak_booked, conflicts = self._compute_peak_booked(conn, item_id, start_d, end_d)
            total_stock = int(item["total_stock"])
            available = max(0, total_stock - peak_booked)

            if qty > available:
                conflict_summary = ", ".join(
                    f"{c['startDate']}..{c['endDate']} ({c['quantity']} booked)" for c in conflicts[:3]
                )
                msg = (
                    f"Booking blocked to prevent double-booking! Only {available} of {total_stock} "
                    f"'{item['name']}' available for {start_d.isoformat()} to {end_d.isoformat()}."
                )
                if conflict_summary:
                    msg += f" Overlapping bookings: {conflict_summary}."
                raise RentalError(
                    msg, status=409, code="DOUBLE_BOOKING_PREVENTED",
                    extra={"availableQty": available, "totalStock": total_stock, "conflicts": conflicts},
                )

            days = (end_d - start_d).days + 1
            rate = float(item["daily_rate"])
            total_amount = round(rate * qty * days, 2)
            if advance_amount > total_amount:
                raise RentalError(f"Advance amount (₹{advance_amount:.2f}) cannot exceed total rental (₹{total_amount:.2f}).")

            balance_due = round(total_amount - advance_amount, 2)
            payment_status = "PAID" if balance_due == 0 else ("PARTIAL" if advance_amount > 0 else "UNPAID")
            booking_code = f"TR-{secrets.token_hex(3).upper()}"

            cur = conn.execute(
                """
                INSERT INTO bookings (
                    booking_code, idempotency_key, item_id, user_id,
                    customer_name, customer_username, customer_phone, alternate_phone, customer_email, customer_address,
                    id_proof_type, id_proof_number, delivery_mode, delivery_address,
                    event_purpose, emergency_contact, special_notes,
                    start_date, end_date, days_count, quantity, daily_rate, total_amount,
                    advance_paid, deposit_collected, deposit_status, balance_due,
                    payment_status, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'CONFIRMED', ?, ?)
                """,
                (
                    booking_code, idempotency_key, item_id, user["id"],
                    customer_name, customer_username, customer_phone, alternate_phone, customer_email, customer_address,
                    id_proof_type, id_proof_number, delivery_mode, delivery_address,
                    event_purpose, emergency_contact, special_notes,
                    start_d.isoformat(), end_d.isoformat(), days, qty, rate, total_amount,
                    advance_amount, deposit_collected, deposit_status, balance_due,
                    payment_status, now, now,
                ),
            )
            booking_id = int(cur.lastrowid)

            if customer_address:
                conn.execute("UPDATE users SET address = ? WHERE id = ? AND (address = '' OR address IS NULL)",
                             (customer_address, user["id"]))

            if advance_amount > 0:
                conn.execute(
                    """
                    INSERT INTO payments (booking_id, amount, method, reference, notes, recorded_by, recorded_at)
                    VALUES (?, ?, ?, ?, 'Advance recorded at booking', ?, ?)
                    """,
                    (booking_id, advance_amount, payment_method, payment_ref, user["id"], now),
                )

            adv_label = f"₹{advance_amount:.0f} ({payment_method})" if advance_amount > 0 else "Not specified yet"
            dep_label = f" | Deposit: ₹{deposit_collected:.0f}" if deposit_collected > 0 else ""
            notif_title = f"New Order: {item['name']} ({booking_code})"
            notif_msg = (
                f"{customer_name} (@{customer_username}, {customer_phone}) booked {qty}× {item['name']} "
                f"({start_d.isoformat()} to {end_d.isoformat()}). Total: ₹{total_amount:.0f} | Advance: {adv_label}{dep_label}."
            )
            ncur = conn.execute(
                """
                INSERT INTO notifications (booking_id, event_type, title, message, is_read, created_at)
                VALUES (?, 'NEW_BOOKING', ?, ?, 0, ?)
                """,
                (booking_id, notif_title, notif_msg, now),
            )
            notif = {
                "id": int(ncur.lastrowid), "bookingId": booking_id, "eventType": "NEW_BOOKING",
                "title": notif_title, "message": notif_msg, "isRead": False, "createdAt": now,
            }
            return self._fetch_booking_detail(conn, booking_id), notif

    def _fetch_booking_detail(self, conn: sqlite3.Connection, booking_id: int) -> dict[str, Any]:
        row = conn.execute(
            """
            SELECT b.*, i.name AS item_name, i.sku AS item_sku, i.category AS item_category,
                   i.icon_key AS item_icon, u.email AS user_email, u.username AS user_username
            FROM bookings b
            JOIN items i ON i.id = b.item_id
            JOIN users u ON u.id = b.user_id
            WHERE b.id = ?
            """,
            (booking_id,),
        ).fetchone()
        if not row:
            raise RentalError("Booking not found.", status=404)
        payments = conn.execute(
            "SELECT id, amount, method, reference, notes, recorded_at FROM payments WHERE booking_id = ? ORDER BY recorded_at ASC",
            (booking_id,),
        ).fetchall()
        today_s = date.today().isoformat()
        is_overdue = row["status"] in ("CONFIRMED", "CHECKED_OUT") and row["end_date"] < today_s
        id_num = row["id_proof_number"] or ""
        return {
            "id": row["id"],
            "bookingCode": row["booking_code"],
            "itemId": row["item_id"],
            "itemName": row["item_name"],
            "itemSku": row["item_sku"],
            "itemCategory": row["item_category"],
            "itemIcon": row["item_icon"],
            "userId": row["user_id"],
            "userEmail": row["user_email"],
            "customerName": row["customer_name"],
            "customerUsername": row["customer_username"] or row["user_username"] or "",
            "customerPhone": row["customer_phone"],
            "alternatePhone": row["alternate_phone"] or "",
            "customerEmail": row["customer_email"] or row["user_email"] or "",
            "customerAddress": row["customer_address"] or "",
            "idProofType": row["id_proof_type"] or "NONE",
            "idProofNumber": id_num,
            "idProofMasked": mask_id_proof(id_num),
            "deliveryMode": row["delivery_mode"] or "SELF_PICKUP",
            "deliveryAddress": row["delivery_address"] or "",
            "eventPurpose": row["event_purpose"] or "",
            "emergencyContact": row["emergency_contact"] or "",
            "specialNotes": row["special_notes"] or "",
            "startDate": row["start_date"],
            "endDate": row["end_date"],
            "daysCount": int(row["days_count"]),
            "quantity": int(row["quantity"]),
            "dailyRate": float(row["daily_rate"]),
            "totalAmount": float(row["total_amount"]),
            "advancePaid": float(row["advance_paid"]),
            "depositCollected": float(row["deposit_collected"] or 0),
            "depositStatus": row["deposit_status"] or "PENDING",
            "lateFee": float(row["late_fee"]),
            "damageFee": float(row["damage_fee"]),
            "grandTotal": round(float(row["total_amount"]) + float(row["late_fee"]) + float(row["damage_fee"]), 2),
            "balanceDue": float(row["balance_due"]),
            "paymentStatus": row["payment_status"],
            "status": row["status"],
            "isOverdue": is_overdue,
            "checkedOutAt": row["checked_out_at"],
            "returnedAt": row["returned_at"],
            "returnCondition": row["return_condition"],
            "returnNotes": row["return_notes"] or "",
            "createdAt": row["created_at"],
            "updatedAt": row["updated_at"],
            "payments": [
                {
                    "id": p["id"], "amount": float(p["amount"]), "method": p["method"],
                    "reference": p["reference"], "notes": p["notes"], "recordedAt": p["recorded_at"],
                }
                for p in payments
            ],
        }

    def list_bookings(self, user: dict[str, Any], status: str | None = None, query: str | None = None) -> list[dict[str, Any]]:
        sql = """
            SELECT b.id FROM bookings b
            JOIN items i ON i.id = b.item_id
            WHERE 1=1
        """
        params: list[Any] = []
        if user["role"] != "owner":
            sql += " AND b.user_id = ?"
            params.append(user["id"])
        if status and status.upper() != "ALL":
            sql += " AND b.status = ?"
            params.append(status.upper())
        if query:
            q = f"%{clean_text(query, 80)}%"
            sql += " AND (b.booking_code LIKE ? OR b.customer_name LIKE ? OR b.customer_username LIKE ? OR b.customer_phone LIKE ? OR i.name LIKE ?)"
            params.extend([q, q, q, q, q])
        sql += " ORDER BY b.created_at DESC, b.id DESC"

        with self.read_conn() as conn:
            ids = [int(r["id"]) for r in conn.execute(sql, params).fetchall()]
            return [self._fetch_booking_detail(conn, bid) for bid in ids]

    def export_bookings_csv(self, user: dict[str, Any]) -> str:
        bookings = self.list_bookings(user, None, None)
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow([
            "Booking Code", "Status", "Order Date", "Item SKU", "Item Name", "Qty",
            "Start Date", "End Date", "Days", "Ordered Person Name", "Username",
            "Primary Phone", "Alternate Phone", "Email", "Customer Address",
            "ID Proof Type", "ID Proof Ref", "Delivery Mode", "Delivery Address",
            "Event Purpose", "Emergency Contact", "Special Notes",
            "Daily Rate", "Base Total", "Late Fee", "Damage Fee", "Grand Total",
            "Advance Paid", "Balance Due", "Payment Status",
            "Deposit Collected", "Deposit Status", "Return Condition", "Return Notes",
        ])
        for b in bookings:
            writer.writerow([csv_safe(v) for v in [
                b["bookingCode"], b["status"], b["createdAt"], b["itemSku"], b["itemName"], b["quantity"],
                b["startDate"], b["endDate"], b["daysCount"], b["customerName"], b["customerUsername"],
                b["customerPhone"], b["alternatePhone"], b["customerEmail"], b["customerAddress"],
                b["idProofType"], b["idProofNumber"], b["deliveryMode"], b["deliveryAddress"],
                b["eventPurpose"], b["emergencyContact"], b["specialNotes"],
                b["dailyRate"], b["totalAmount"], b["lateFee"], b["damageFee"], b["grandTotal"],
                b["advancePaid"], b["balanceDue"], b["paymentStatus"],
                b["depositCollected"], b["depositStatus"], b["returnCondition"] or "", b["returnNotes"],
            ]])
        return buf.getvalue()

    def list_customers(self) -> list[dict[str, Any]]:
        with self.read_conn() as conn:
            rows = conn.execute(
                """
                SELECT u.id, u.username, u.name, u.email, u.phone, u.address, u.created_at,
                       COUNT(b.id) AS total_bookings,
                       SUM(CASE WHEN b.status IN ('CONFIRMED','CHECKED_OUT') THEN 1 ELSE 0 END) AS active_bookings,
                       COALESCE(SUM(CASE WHEN b.status != 'CANCELLED' THEN b.advance_paid ELSE 0 END), 0) AS total_paid,
                       COALESCE(SUM(CASE WHEN b.status != 'CANCELLED' THEN b.balance_due ELSE 0 END), 0) AS total_balance,
                       COALESCE(SUM(CASE WHEN b.deposit_status = 'HELD' THEN b.deposit_collected ELSE 0 END), 0) AS held_deposit
                FROM users u
                LEFT JOIN bookings b ON b.user_id = u.id
                WHERE u.role = 'customer'
                GROUP BY u.id
                ORDER BY total_bookings DESC, u.name ASC
                """
            ).fetchall()
            return [
                {
                    "id": r["id"],
                    "username": r["username"] or "",
                    "name": r["name"],
                    "email": r["email"],
                    "phone": r["phone"],
                    "address": r["address"] or "",
                    "createdAt": r["created_at"],
                    "totalBookings": int(r["total_bookings"] or 0),
                    "activeBookings": int(r["active_bookings"] or 0),
                    "totalPaid": round(float(r["total_paid"] or 0), 2),
                    "totalBalance": round(float(r["total_balance"] or 0), 2),
                    "heldDeposit": round(float(r["held_deposit"] or 0), 2),
                }
                for r in rows
            ]

    def get_booking(self, user: dict[str, Any], booking_id: int) -> dict[str, Any]:
        with self.read_conn() as conn:
            data = self._fetch_booking_detail(conn, booking_id)
            if user["role"] != "owner" and data["userId"] != user["id"]:
                raise RentalError("Access denied.", status=403, code="FORBIDDEN")
            return data

    def _recalc_payment_totals(self, conn: sqlite3.Connection, booking_id: int) -> None:
        b = conn.execute(
            "SELECT total_amount, late_fee, damage_fee FROM bookings WHERE id = ?", (booking_id,)
        ).fetchone()
        paid = conn.execute(
            "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE booking_id = ?", (booking_id,)
        ).fetchone()[0]
        paid = round(float(paid), 2)
        grand = round(float(b["total_amount"]) + float(b["late_fee"]) + float(b["damage_fee"]), 2)
        balance = round(max(0.0, grand - paid), 2)
        pstatus = "PAID" if balance == 0 else ("PARTIAL" if paid > 0 else "UNPAID")
        conn.execute(
            "UPDATE bookings SET advance_paid = ?, balance_due = ?, payment_status = ?, updated_at = ? WHERE id = ?",
            (paid, balance, pstatus, utc_now_iso(), booking_id),
        )

    def record_payment(self, owner: dict[str, Any], booking_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        amount = safe_float(payload.get("amount"), min_val=0.01, max_val=10_000_000.0)
        method = clean_text(payload.get("method"), 24).upper() or "CASH"
        if method not in PAYMENT_METHODS:
            method = "OTHER"
        reference = clean_text(payload.get("reference"), 80)
        notes = clean_text(payload.get("notes"), 240)
        now = utc_now_iso()

        with self.write_tx() as conn:
            if not conn.execute("SELECT id FROM bookings WHERE id = ?", (booking_id,)).fetchone():
                raise RentalError("Booking not found.", status=404)
            conn.execute(
                """
                INSERT INTO payments (booking_id, amount, method, reference, notes, recorded_by, recorded_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (booking_id, amount, method, reference, notes, owner["id"], now),
            )
            self._recalc_payment_totals(conn, booking_id)
            return self._fetch_booking_detail(conn, booking_id)

    def checkout_booking(self, owner: dict[str, Any], booking_id: int) -> dict[str, Any]:
        now = utc_now_iso()
        with self.write_tx() as conn:
            b = conn.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,)).fetchone()
            if not b:
                raise RentalError("Booking not found.", status=404)
            if b["status"] != "CONFIRMED":
                raise RentalError(f"Only CONFIRMED bookings can be checked out (current: {b['status']}).", status=409)
            conn.execute(
                "UPDATE bookings SET status = 'CHECKED_OUT', checked_out_at = ?, updated_at = ? WHERE id = ?",
                (now, now, booking_id),
            )
            return self._fetch_booking_detail(conn, booking_id)

    def checkin_booking(self, owner: dict[str, Any], booking_id: int, payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        condition = clean_text(payload.get("condition"), 30).upper() or "GOOD"
        if condition not in RETURN_CONDITIONS:
            condition = "GOOD"
        notes = clean_text(payload.get("returnNotes"), 400)
        late_fee = safe_float(payload.get("lateFee"), default=0.0, min_val=0.0)
        damage_fee = safe_float(payload.get("damageFee"), default=0.0, min_val=0.0)
        settled_amount = safe_float(payload.get("settledAmount"), default=0.0, min_val=0.0)
        deposit_status = clean_text(payload.get("depositStatus"), 20).upper()
        if deposit_status not in DEPOSIT_STATUSES:
            deposit_status = ""
        payment_method = clean_text(payload.get("paymentMethod"), 24).upper() or "CASH"
        if payment_method not in PAYMENT_METHODS:
            payment_method = "OTHER"
        now = utc_now_iso()

        with self.write_tx() as conn:
            b = conn.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,)).fetchone()
            if not b:
                raise RentalError("Booking not found.", status=404)
            if b["status"] not in ("CONFIRMED", "CHECKED_OUT"):
                raise RentalError(f"Cannot check in a {b['status']} booking.", status=409)
            final_dep_status = deposit_status or ("REFUNDED" if float(b["deposit_collected"] or 0) > 0 and damage_fee == 0 else (b["deposit_status"] or "PENDING"))

            conn.execute(
                """
                UPDATE bookings
                SET status = 'RETURNED', returned_at = ?, return_condition = ?,
                    return_notes = ?, late_fee = ?, damage_fee = ?, deposit_status = ?, updated_at = ?
                WHERE id = ?
                """,
                (now, condition, notes, late_fee, damage_fee, final_dep_status, now, booking_id),
            )
            if settled_amount > 0:
                conn.execute(
                    """
                    INSERT INTO payments (booking_id, amount, method, reference, notes, recorded_by, recorded_at)
                    VALUES (?, ?, ?, '', 'Final settlement at return check-in', ?, ?)
                    """,
                    (booking_id, settled_amount, payment_method, owner["id"], now),
                )
            self._recalc_payment_totals(conn, booking_id)

            notif_title = f"Returned: {b['booking_code']} ({condition})"
            notif_msg = f"Checked in from {b['customer_name']} (@{b['customer_username']}). Deposit: {final_dep_status}. Stock released."
            ncur = conn.execute(
                """
                INSERT INTO notifications (booking_id, event_type, title, message, is_read, created_at)
                VALUES (?, 'RETURN_CHECKIN', ?, ?, 0, ?)
                """,
                (booking_id, notif_title, notif_msg, now),
            )
            notif = {
                "id": int(ncur.lastrowid), "bookingId": booking_id, "eventType": "RETURN_CHECKIN",
                "title": notif_title, "message": notif_msg, "isRead": False, "createdAt": now,
            }
            return self._fetch_booking_detail(conn, booking_id), notif

    def cancel_booking(self, user: dict[str, Any], booking_id: int) -> tuple[dict[str, Any], dict[str, Any]]:
        now = utc_now_iso()
        with self.write_tx() as conn:
            b = conn.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,)).fetchone()
            if not b:
                raise RentalError("Booking not found.", status=404)
            if user["role"] != "owner" and b["user_id"] != user["id"]:
                raise RentalError("Access denied.", status=403)
            if b["status"] != "CONFIRMED":
                raise RentalError(f"Only CONFIRMED bookings can be cancelled (current: {b['status']}).", status=409)
            conn.execute("UPDATE bookings SET status = 'CANCELLED', updated_at = ? WHERE id = ?", (now, booking_id))
            notif_title = f"Cancelled: {b['booking_code']}"
            notif_msg = f"{b['customer_name']} (@{b['customer_username']}) cancelled {b['start_date']} to {b['end_date']}. Dates are free again."
            ncur = conn.execute(
                """
                INSERT INTO notifications (booking_id, event_type, title, message, is_read, created_at)
                VALUES (?, 'BOOKING_CANCELLED', ?, ?, 0, ?)
                """,
                (booking_id, notif_title, notif_msg, now),
            )
            notif = {
                "id": int(ncur.lastrowid), "bookingId": booking_id, "eventType": "BOOKING_CANCELLED",
                "title": notif_title, "message": notif_msg, "isRead": False, "createdAt": now,
            }
            return self._fetch_booking_detail(conn, booking_id), notif

    # ---------- Owner Summary & Notifications ----------

    def get_owner_summary(self) -> dict[str, Any]:
        today_s = date.today().isoformat()
        with self.read_conn() as conn:
            total_items = conn.execute("SELECT COUNT(*) FROM items WHERE is_active = 1").fetchone()[0]
            total_units = conn.execute("SELECT COALESCE(SUM(total_stock), 0) FROM items WHERE is_active = 1").fetchone()[0]
            total_customers = conn.execute("SELECT COUNT(*) FROM users WHERE role = 'customer'").fetchone()[0]
            active_bookings = conn.execute("SELECT COUNT(*) FROM bookings WHERE status IN ('CONFIRMED', 'CHECKED_OUT')").fetchone()[0]
            checked_out = conn.execute("SELECT COUNT(*) FROM bookings WHERE status = 'CHECKED_OUT'").fetchone()[0]
            overdue_returns = conn.execute(
                "SELECT COUNT(*) FROM bookings WHERE status IN ('CONFIRMED', 'CHECKED_OUT') AND end_date < ?", (today_s,)
            ).fetchone()[0]
            advance_collected = conn.execute("SELECT COALESCE(SUM(advance_paid), 0) FROM bookings WHERE status != 'CANCELLED'").fetchone()[0]
            pending_balance = conn.execute("SELECT COALESCE(SUM(balance_due), 0) FROM bookings WHERE status != 'CANCELLED'").fetchone()[0]
            deposits_held = conn.execute("SELECT COALESCE(SUM(deposit_collected), 0) FROM bookings WHERE deposit_status = 'HELD' AND status != 'CANCELLED'").fetchone()[0]
            unread_notifications = conn.execute("SELECT COUNT(*) FROM notifications WHERE is_read = 0").fetchone()[0]
            return {
                "totalItems": int(total_items),
                "totalUnits": int(total_units),
                "totalCustomers": int(total_customers),
                "activeBookings": int(active_bookings),
                "checkedOutCount": int(checked_out),
                "overdueReturns": int(overdue_returns),
                "advanceCollected": round(float(advance_collected), 2),
                "pendingBalance": round(float(pending_balance), 2),
                "depositsHeld": round(float(deposits_held), 2),
                "unreadNotifications": int(unread_notifications),
            }

    def list_notifications(self, since_id: int = 0, unread_only: bool = False) -> dict[str, Any]:
        sql = "SELECT * FROM notifications WHERE id > ?"
        params: list[Any] = [since_id]
        if unread_only:
            sql += " AND is_read = 0"
        sql += " ORDER BY id DESC LIMIT 50"
        with self.read_conn() as conn:
            rows = conn.execute(sql, params).fetchall()
            unread_count = conn.execute("SELECT COUNT(*) FROM notifications WHERE is_read = 0").fetchone()[0]
            return {
                "unreadCount": int(unread_count),
                "notifications": [
                    {
                        "id": int(r["id"]), "bookingId": r["booking_id"], "eventType": r["event_type"],
                        "title": r["title"], "message": r["message"], "isRead": bool(r["is_read"]),
                        "createdAt": r["created_at"],
                    }
                    for r in rows
                ],
            }

    def mark_notifications_read(self, notification_id: int | None = None, mark_all: bool = False) -> int:
        with self.write_tx() as conn:
            if mark_all:
                conn.execute("UPDATE notifications SET is_read = 1 WHERE is_read = 0")
            elif notification_id is not None:
                conn.execute("UPDATE notifications SET is_read = 1 WHERE id = ?", (notification_id,))
            return int(conn.execute("SELECT COUNT(*) FROM notifications WHERE is_read = 0").fetchone()[0])

    def get_setting(self, key: str, default: str = "") -> str:
        with self.read_conn() as conn:
            row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
            return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self.write_tx() as conn:
            conn.execute(
                "INSERT INTO app_settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
