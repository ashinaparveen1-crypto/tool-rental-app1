# 26BCT003 — RentGuard Tools & Event Equipment Rental System
*Student repository — Ashina praveen (`26BCT003`)*

A collision-free business rental app built with **Python** (backend REST/SSE API + SQLite + web hosting), a **responsive Website / PWA**, and a **native Java Android APK** that you can share directly with friends.

## Problem Solved
Rental shops handling tents, speakers, generators, and power tools often **double-book** the same item for overlapping dates. RentGuard prevents this by:
1. **Item Catalogue** — Tents, speakers, power tools, lighting, generators, and furniture with stock quantities, daily rates, and suggested deposit.
2. **Date-Wise Availability Before Booking** — Interactive availability search and monthly color-coded calendar (`Green = Open`, `Amber = Limited`, `Red = Full`).
3. **Atomic Collision Prevention** — Both Python (`backend/database.py`) and Java (`RentalDatabaseHelper.java`) run `BEGIN IMMEDIATE` SQLite transactions checking exact day-by-day occupancy (`bookedQty + requestedQty <= totalStock`). Overlapping requests are rejected with `409 Conflict` (`DOUBLE_BOOKING_PREVENTED`).
4. **Advance Payment Records** — Supports `₹0` (not specified yet), partial advance, or full payment across UPI, Cash, Bank Transfer, or Card. Automatically tracks **Balance Due**, payment history, and printable receipts.
5. **Return Check-In** — Owner-only workflow to mark items returned, record condition (`GOOD`, `MINOR_WEAR`, `DAMAGED`, `MISSING_PART`), late/damage fees, and final settlement. Stock is immediately freed for new bookings.
6. **Owner Mobile Notifications** —
   - **Android APK:** Native Android `NotificationChannel` alerts appear in the notification shade immediately in local mode, and via `NotificationPollService` when connected to the Python server.
   - **Website:** Real-time **Server-Sent Events (SSE)** popup alerts, sound chime, and browser notifications.
   - **Anywhere over mobile data:** Configure a free **ntfy.sh** topic or webhook URL in **Owner Hub → Mobile Alert Settings**.
7. **Built-In Security** —
   - PBKDF2-HMAC-SHA256 salted password hashing (120,000 iterations) in both Python and Java.
   - Constant-time credential verification & revocable hashed session tokens.
   - Role-based access control (`customer` vs `owner`): customers see only their own bookings; only the owner can record payments, check in returns, manage stock, or view alerts.
   - Parameterized SQL queries, HTML escaping against XSS, security headers (CSP, `X-Frame-Options: DENY`, `nosniff`), and login rate limiting.

## Deliverables
- **`dist/RentGuard-Tools-Rental.apk`** — Compiled, installable Android APK (Java) ready to share on WhatsApp/Drive with friends!
- **`backend/server.py` & `backend/database.py`** — Pure Python standard-library backend (zero `pip install` needed).
- **`web/`** — Mobile-first responsive website & PWA served by Python.
- **`android/`** — Full Java Android Studio / Gradle project source code.
- **`start-website.bat`** — One-click Windows launcher for the website server.

## Environment Variables (Security & Render Deployment)
All owner and demo account passwords are supplied via environment variables — **no weak default passwords are hardcoded in the Python backend**.

| Variable | Required | Default | Purpose |
| :--- | :--- | :--- | :--- |
| `PORT` | Auto on Render | `8000` | HTTP port bound on `0.0.0.0` (falls back to `RENTGUARD_PORT`). |
| `RENTGUARD_OWNER_USERNAME` | Recommended | `owner` | Initial Shop Owner username. |
| `RENTGUARD_OWNER_EMAIL` | Recommended | `owner@rentguard.local` | Initial Shop Owner email. |
| `RENTGUARD_OWNER_PASSWORD` | **Yes (min 8 chars)** | Random one-time password logged once | Shop Owner login password. |
| `RENTGUARD_SEED_DEMO` | Optional | `0` (disabled unless `RENTGUARD_DEMO_PASSWORD` is set) | Set to `1` only if you want sample customer accounts (`ravi.kumar`, `priya.sharma`, `arjun.patel`, `meena.nair`). |
| `RENTGUARD_DEMO_PASSWORD` | Only if seeding demo | *(none)* | Password for seeded demo customer accounts (min 8 chars). |
| `RENTGUARD_SYNC_ENV_PASSWORDS` | Optional | `1` | Keeps owner/demo password hashes synced with env vars on startup. |
| `RENTGUARD_DB_PATH` | Optional | `backend/rentguard.db` | SQLite database file path (use `/tmp/rentguard.db` on Render free tier). |
| `RENTGUARD_NTFY_TOPIC` | Optional | *(none)* | Free `ntfy.sh` topic for instant push alerts to owner mobile. |
| `RENTGUARD_WEBHOOK_URL` | Optional | *(none)* | Optional webhook URL for external order alerts. |

### Render Free Web Service Settings
- **Root Directory:** *(leave blank or `.`)*
- **Build Command:** `python --version`
- **Start Command:** `python backend/server.py`
- **Health Check Path:** `/api/health`

## How to Run the Website (Python)
1. If Python 3 is not yet installed on Windows:
   ```powershell
   winget install Python.Python.3.12
   ```
2. Double-click `start-website.bat` (or run `python backend/server.py`).
3. Open `http://localhost:8000` on your PC.
4. Share the printed **Wi-Fi URL** (e.g., `http://192.168.29.135:8000`) with friends on the same Wi-Fi!

## How to Share & Use the Android APK
1. Send `dist/RentGuard-Tools-Rental.apk` to your friends or install it on your own Android phone.
2. Open the APK — it works **100% standalone offline** right out of the box using its built-in **Java SQLite** database and native Android notifications.
3. To sync multiple phones together with the **Python server**, open **Share & Connect** inside the app and enter your server URL (e.g. `http://192.168.29.135:8000`). Sign in as Owner on your phone to receive background mobile notifications whenever friends place orders!

## Running Automated Tests
```powershell
python -m unittest discover -s backend/tests -v
```
