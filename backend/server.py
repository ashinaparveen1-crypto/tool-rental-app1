"""RentGuard Tools Rental HTTP/REST/SSE Server (Pure Python Standard Library)."""

from __future__ import annotations

import json
import mimetypes
import os
import queue
import re
import socket
import threading
import time
import urllib.error
import urllib.request
from collections import defaultdict, deque
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from database import RentalDatabase, RentalError, clean_text

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB_DIR = os.path.join(BASE_DIR, "web")
DEFAULT_DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "rentguard.db")
MAX_BODY_BYTES = 1_048_576  # 1 MB


class NotificationHub:
    """In-memory pub/sub for live Server-Sent Events (SSE) owner alerts."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: list[queue.Queue[dict[str, Any]]] = []

    def subscribe(self) -> queue.Queue[dict[str, Any]]:
        q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=50)
        with self._lock:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue[dict[str, Any]]) -> None:
        with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def publish(self, event: dict[str, Any]) -> None:
        with self._lock:
            targets = list(self._subscribers)
        for q in targets:
            try:
                q.put_nowait(event)
            except queue.Full:
                pass


class LoginRateLimiter:
    """Lightweight sliding-window IP limiter against brute-force login attempts."""

    def __init__(self, max_attempts: int = 12, window_seconds: int = 60) -> None:
        self.max_attempts = max_attempts
        self.window = window_seconds
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, client_ip: str) -> bool:
        now = time.monotonic()
        with self._lock:
            dq = self._hits[client_ip]
            while dq and now - dq[0] > self.window:
                dq.popleft()
            if len(dq) >= self.max_attempts:
                return False
            dq.append(now)
            return True


def dispatch_external_owner_alert(db: RentalDatabase, notif: dict[str, Any]) -> None:
    """Optional background push to owner mobile via ntfy.sh or webhook URL."""
    ntfy_topic = os.environ.get("RENTGUARD_NTFY_TOPIC") or db.get_setting("ntfy_topic", "")
    webhook_url = os.environ.get("RENTGUARD_WEBHOOK_URL") or db.get_setting("webhook_url", "")
    if not ntfy_topic and not webhook_url:
        return

    def _send() -> None:
        if ntfy_topic:
            safe_topic = re.sub(r"[^A-Za-z0-9_\-]", "", ntfy_topic)
            if safe_topic:
                try:
                    req = urllib.request.Request(
                        f"https://ntfy.sh/{safe_topic}",
                        data=notif["message"].encode("utf-8"),
                        headers={
                            "Title": notif["title"][:100],
                            "Priority": "high",
                            "Tags": "package,bell",
                        },
                        method="POST",
                    )
                    urllib.request.urlopen(req, timeout=6).read()
                except (urllib.error.URLError, TimeoutError, ValueError):
                    pass

        if webhook_url and webhook_url.startswith(("https://", "http://")):
            try:
                body = json.dumps(notif).encode("utf-8")
                req = urllib.request.Request(
                    webhook_url,
                    data=body,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                urllib.request.urlopen(req, timeout=6).read()
            except (urllib.error.URLError, TimeoutError, ValueError):
                pass

    threading.Thread(target=_send, daemon=True).start()


def make_handler(db: RentalDatabase, hub: NotificationHub, limiter: LoginRateLimiter):
    class RentGuardHandler(BaseHTTPRequestHandler):
        server_version = "RentGuard/1.0"

        def log_message(self, format: str, *args: Any) -> None:
            # Keep logs concise and avoid leaking query tokens.
            msg = format % args
            msg = re.sub(r"token=[^&\s]+", "token=REDACTED", msg)
            print(f"[{self.address_string()}] {msg}", flush=True)

        def _send_security_headers(self) -> None:
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none';",
            )
            origin = self.headers.get("Origin")
            if origin:
                # Allow mobile WebView / LAN origins when using token auth.
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, OPTIONS")

        def _send_json(self, status: int, data: dict[str, Any]) -> None:
            raw = json.dumps(data).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self._send_security_headers()
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict[str, Any]:
            length_hdr = self.headers.get("Content-Length", "0")
            try:
                length = int(length_hdr)
            except ValueError as exc:
                raise RentalError("Invalid Content-Length header.") from exc
            if length < 0 or length > MAX_BODY_BYTES:
                raise RentalError("Request body too large.", status=413)
            if length == 0:
                return {}
            body = self.rfile.read(length)
            try:
                parsed = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise RentalError("Malformed JSON payload.") from exc
            if not isinstance(parsed, dict):
                raise RentalError("JSON payload must be an object.")
            return parsed

        def _extract_token(self, query: dict[str, list[str]]) -> str | None:
            auth = self.headers.get("Authorization", "")
            if auth.startswith("Bearer "):
                return auth[7:].strip()
            if "token" in query and query["token"]:
                return query["token"][0].strip()
            return None

        def _require_auth(self, query: dict[str, list[str]]) -> dict[str, Any]:
            user = db.get_user_by_token(self._extract_token(query))
            if not user:
                raise RentalError("Please sign in to continue.", status=401, code="UNAUTHORIZED")
            return user

        def _require_owner(self, query: dict[str, list[str]]) -> dict[str, Any]:
            user = self._require_auth(query)
            if user["role"] != "owner":
                raise RentalError("Owner privileges are required for this action.", status=403, code="FORBIDDEN")
            return user

        def _serve_static(self, path: str) -> None:
            if path in ("/", "/index.html"):
                rel = "index.html"
            else:
                rel = path.lstrip("/")
            # Prevent path traversal.
            norm = os.path.normpath(os.path.join(WEB_DIR, rel))
            if not norm.startswith(os.path.abspath(WEB_DIR)) or not os.path.isfile(norm):
                self._send_json(404, {"ok": False, "error": "Not found"})
                return
            mime, _ = mimetypes.guess_type(norm)
            if norm.endswith(".webmanifest") or norm.endswith("manifest.json"):
                mime = "application/manifest+json"
            with open(norm, "rb") as fh:
                data = fh.read()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", f"{mime or 'application/octet-stream'}; charset=utf-8" if (mime or "").startswith("text/") or mime == "application/javascript" else (mime or "application/octet-stream"))
            self.send_header("Content-Length", str(len(data)))
            self._send_security_headers()
            self.end_headers()
            self.wfile.write(data)

        def _handle_sse(self, query: dict[str, list[str]]) -> None:
            self._require_owner(query)
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Connection", "keep-alive")
            self.send_header("Cache-Control", "no-cache")
            self._send_security_headers()
            self.end_headers()

            q = hub.subscribe()
            try:
                self.wfile.write(b": connected\n\n")
                self.wfile.flush()
                while True:
                    try:
                        event = q.get(timeout=20.0)
                        payload = f"event: notification\ndata: {json.dumps(event)}\n\n".encode("utf-8")
                    except queue.Empty:
                        payload = b": heartbeat\n\n"
                    self.wfile.write(payload)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                hub.unsubscribe(q)

        def do_OPTIONS(self) -> None:
            self.send_response(HTTPStatus.NO_CONTENT)
            self._send_security_headers()
            self.end_headers()

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            query = parse_qs(parsed.query)
            if not path.startswith("/api/"):
                self._serve_static(path)
                return

            try:
                if path == "/api/health":
                    ntfy_cfg = bool(os.environ.get("RENTGUARD_NTFY_TOPIC") or db.get_setting("ntfy_topic", ""))
                    webhook_cfg = bool(os.environ.get("RENTGUARD_WEBHOOK_URL") or db.get_setting("webhook_url", ""))
                    self._send_json(200, {
                        "ok": True,
                        "app": "RentGuard Tools Rental",
                        "version": "1.0.0",
                        "mode": "python-server",
                        "ownerAlertsConfigured": ntfy_cfg or webhook_cfg,
                    })
                    return

                if path == "/api/auth/me":
                    user = self._require_auth(query)
                    self._send_json(200, {"ok": True, "user": user})
                    return

                if path == "/api/items":
                    start_s = query.get("startDate", [None])[0]
                    end_s = query.get("endDate", [None])[0]
                    cat = query.get("category", [None])[0]
                    q_text = query.get("q", [None])[0]
                    include_inactive = query.get("all", ["0"])[0] == "1"
                    if include_inactive:
                        self._require_owner(query)
                    items = db.list_items(start_s, end_s, cat, q_text, include_inactive=include_inactive)
                    self._send_json(200, {"ok": True, "items": items})
                    return

                m_cal = re.match(r"^/api/items/(\d+)/calendar$", path)
                if m_cal:
                    month = query.get("month", [None])[0]
                    cal = db.get_item_calendar(int(m_cal.group(1)), month)
                    self._send_json(200, {"ok": True, **cal})
                    return

                if path == "/api/bookings":
                    user = self._require_auth(query)
                    status = query.get("status", [None])[0]
                    q_text = query.get("q", [None])[0]
                    bookings = db.list_bookings(user, status, q_text)
                    self._send_json(200, {"ok": True, "bookings": bookings})
                    return

                m_bk = re.match(r"^/api/bookings/(\d+)$", path)
                if m_bk:
                    user = self._require_auth(query)
                    booking = db.get_booking(user, int(m_bk.group(1)))
                    self._send_json(200, {"ok": True, "booking": booking})
                    return

                if path == "/api/bookings/export":
                    owner = self._require_owner(query)
                    csv_data = db.export_bookings_csv(owner)
                    raw = csv_data.encode("utf-8")
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/csv; charset=utf-8")
                    self.send_header("Content-Disposition", 'attachment; filename="rentguard-bookings-report.csv"')
                    self.send_header("Content-Length", str(len(raw)))
                    self._send_security_headers()
                    self.end_headers()
                    self.wfile.write(raw)
                    return

                if path == "/api/owner/customers":
                    self._require_owner(query)
                    self._send_json(200, {"ok": True, "customers": db.list_customers()})
                    return

                if path == "/api/owner/summary":
                    self._require_owner(query)
                    self._send_json(200, {"ok": True, "summary": db.get_owner_summary()})
                    return

                if path == "/api/notifications":
                    self._require_owner(query)
                    unread = query.get("unread", ["0"])[0] == "1"
                    self._send_json(200, {"ok": True, **db.list_notifications(0, unread_only=unread)})
                    return

                if path == "/api/notifications/poll":
                    self._require_owner(query)
                    try:
                        since_id = int(query.get("sinceId", ["0"])[0])
                    except ValueError:
                        since_id = 0
                    self._send_json(200, {"ok": True, **db.list_notifications(since_id=since_id, unread_only=True)})
                    return

                if path == "/api/notifications/stream":
                    self._handle_sse(query)
                    return

                if path == "/api/settings/webhook":
                    self._require_owner(query)
                    topic = db.get_setting("ntfy_topic", "")
                    webhook = db.get_setting("webhook_url", "")
                    self._send_json(200, {
                        "ok": True,
                        "ntfyTopic": topic,
                        "webhookConfigured": bool(webhook),
                    })
                    return

                self._send_json(404, {"ok": False, "error": "Endpoint not found."})
            except RentalError as exc:
                self._send_json(exc.status, {"ok": False, "error": exc.message, "code": exc.code, **exc.extra})
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            except Exception as exc:
                print(f"[ERROR] GET {path}: {exc}")
                self._send_json(500, {"ok": False, "error": "Internal server error."})

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            query = parse_qs(parsed.query)

            try:
                body = self._read_json()

                if path == "/api/auth/register":
                    if not limiter.allow(self.client_address[0]):
                        raise RentalError("Too many requests. Please wait a minute.", status=429)
                    res = db.register_customer(body)
                    self._send_json(201, {"ok": True, **res})
                    return

                if path == "/api/auth/login":
                    if not limiter.allow(self.client_address[0]):
                        raise RentalError("Too many login attempts. Please wait a minute.", status=429)
                    res = db.login(body)
                    self._send_json(200, {"ok": True, **res})
                    return

                if path == "/api/auth/logout":
                    db.logout(self._extract_token(query))
                    self._send_json(200, {"ok": True})
                    return

                if path == "/api/auth/change-password":
                    user = self._require_auth(query)
                    db.change_password(user["id"], str(body.get("currentPassword") or ""), str(body.get("newPassword") or ""))
                    self._send_json(200, {"ok": True, "message": "Password updated. Please sign in again."})
                    return

                if path == "/api/items":
                    self._require_owner(query)
                    item = db.save_item(body, item_id=None)
                    self._send_json(201, {"ok": True, "item": item})
                    return

                if path == "/api/bookings/check":
                    result = db.check_availability(body)
                    self._send_json(200, {"ok": True, **result})
                    return

                if path == "/api/bookings":
                    user = self._require_auth(query)
                    booking, notif = db.create_booking(user, body)
                    if notif:
                        hub.publish(notif)
                        dispatch_external_owner_alert(db, notif)
                    self._send_json(201, {"ok": True, "booking": booking, "ownerNotified": notif is not None})
                    return

                m_pay = re.match(r"^/api/bookings/(\d+)/payment$", path)
                if m_pay:
                    owner = self._require_owner(query)
                    booking = db.record_payment(owner, int(m_pay.group(1)), body)
                    self._send_json(200, {"ok": True, "booking": booking})
                    return

                m_out = re.match(r"^/api/bookings/(\d+)/checkout$", path)
                if m_out:
                    owner = self._require_owner(query)
                    booking = db.checkout_booking(owner, int(m_out.group(1)))
                    self._send_json(200, {"ok": True, "booking": booking})
                    return

                m_in = re.match(r"^/api/bookings/(\d+)/checkin$", path)
                if m_in:
                    owner = self._require_owner(query)
                    booking, notif = db.checkin_booking(owner, int(m_in.group(1)), body)
                    hub.publish(notif)
                    dispatch_external_owner_alert(db, notif)
                    self._send_json(200, {"ok": True, "booking": booking})
                    return

                m_cancel = re.match(r"^/api/bookings/(\d+)/cancel$", path)
                if m_cancel:
                    user = self._require_auth(query)
                    booking, notif = db.cancel_booking(user, int(m_cancel.group(1)))
                    hub.publish(notif)
                    self._send_json(200, {"ok": True, "booking": booking})
                    return

                if path == "/api/notifications/read":
                    self._require_owner(query)
                    nid = body.get("notificationId")
                    mark_all = bool(body.get("all", False))
                    unread = db.mark_notifications_read(int(nid) if nid is not None else None, mark_all=mark_all)
                    self._send_json(200, {"ok": True, "unreadCount": unread})
                    return

                if path == "/api/settings/webhook":
                    self._require_owner(query)
                    topic = re.sub(r"[^A-Za-z0-9_\-]", "", clean_text(body.get("ntfyTopic"), 80))
                    webhook_url = clean_text(body.get("webhookUrl"), 300)
                    if webhook_url and not webhook_url.startswith(("https://", "http://")):
                        raise RentalError("Webhook URL must start with https:// or http://")
                    db.set_setting("ntfy_topic", topic)
                    if "webhookUrl" in body:
                        db.set_setting("webhook_url", webhook_url)
                    self._send_json(200, {"ok": True, "ntfyTopic": topic, "webhookConfigured": bool(db.get_setting("webhook_url", ""))})
                    return

                self._send_json(404, {"ok": False, "error": "Endpoint not found."})
            except RentalError as exc:
                self._send_json(exc.status, {"ok": False, "error": exc.message, "code": exc.code, **exc.extra})
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            except Exception as exc:
                print(f"[ERROR] POST {path}: {exc}")
                self._send_json(500, {"ok": False, "error": "Internal server error."})

        def do_PUT(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            query = parse_qs(parsed.query)
            try:
                body = self._read_json()
                m_item = re.match(r"^/api/items/(\d+)$", path)
                if m_item:
                    self._require_owner(query)
                    item = db.save_item(body, item_id=int(m_item.group(1)))
                    self._send_json(200, {"ok": True, "item": item})
                    return
                self._send_json(404, {"ok": False, "error": "Endpoint not found."})
            except RentalError as exc:
                self._send_json(exc.status, {"ok": False, "error": exc.message, "code": exc.code, **exc.extra})
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})

    return RentGuardHandler


def get_lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def create_server(host: str = "0.0.0.0", port: int = 8000, db_path: str = DEFAULT_DB_PATH) -> tuple[ThreadingHTTPServer, RentalDatabase, NotificationHub]:
    db = RentalDatabase(db_path)
    hub = NotificationHub()
    limiter = LoginRateLimiter()
    handler = make_handler(db, hub, limiter)
    server = ThreadingHTTPServer((host, port), handler)
    return server, db, hub


def main() -> None:
    host = os.environ.get("RENTGUARD_HOST", "0.0.0.0")
    # Render injects PORT dynamically; fall back to RENTGUARD_PORT or 8000 locally.
    port = int(os.environ.get("PORT") or os.environ.get("RENTGUARD_PORT") or "8000")
    db_path = os.environ.get("RENTGUARD_DB_PATH", DEFAULT_DB_PATH)
    is_render = bool(os.environ.get("RENDER"))
    public_url = os.environ.get("RENDER_EXTERNAL_URL", "")
    server, _, _ = create_server(host, port, db_path)
    lan_ip = get_lan_ip()
    print("=" * 58, flush=True)
    print("  RentGuard — Tools & Equipment Rental Server", flush=True)
    print("=" * 58, flush=True)
    print(f"  Listening on  : http://{host}:{port}", flush=True)
    if public_url:
        print(f"  Public URL    : {public_url}", flush=True)
    else:
        print(f"  Local Website : http://localhost:{port}", flush=True)
        print(f"  Share on Wi-Fi: http://{lan_ip}:{port}", flush=True)
        print(f"  Android App   : Point server URL to http://{lan_ip}:{port}", flush=True)
    print(f"  Environment   : {'Render' if is_render else 'Local'}", flush=True)
    print(f"  Database      : {db_path}", flush=True)
    print(f"  Health Check  : /api/health", flush=True)
    print("=" * 58, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down RentGuard server...", flush=True)
        server.server_close()


if __name__ == "__main__":
    main()
