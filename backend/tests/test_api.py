"""Automated tests for RentGuard anti-double-booking, security, payments, and alerts."""

from __future__ import annotations

import concurrent.futures
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from server import create_server


class RentGuardAPITests(unittest.TestCase):
    def setUp(self) -> None:
        self.owner_pw = "TestOwner#9281!"
        self.demo_pw = "TestCust#4419!"
        os.environ["RENTGUARD_OWNER_EMAIL"] = "owner@rentguard.local"
        os.environ["RENTGUARD_OWNER_USERNAME"] = "owner"
        os.environ["RENTGUARD_OWNER_PASSWORD"] = self.owner_pw
        os.environ["RENTGUARD_DEMO_PASSWORD"] = self.demo_pw
        os.environ["RENTGUARD_SEED_DEMO"] = "1"
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test.db")
        self.server, self.db, self.hub = create_server("127.0.0.1", 0, self.db_path)
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.tmpdir.cleanup()

    def _req(self, method: str, path: str, body: dict | None = None, token: str | None = None) -> tuple[int, dict]:
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def _login(self, email: str, password: str) -> str:
        status, res = self._req("POST", "/api/auth/login", {"email": email, "password": password})
        self.assertEqual(status, 200)
        return res["token"]

    def test_double_booking_prevented_and_released_on_checkin(self) -> None:
        owner_tok = self._login("owner@rentguard.local", self.owner_pw)
        cust_tok = self._login("customer@rentguard.local", self.demo_pw)

        # Create a 1-unit exclusive item to verify strict collision blocking.
        st, created = self._req(
            "POST",
            "/api/items",
            {"sku": "TST-001", "name": "Concert Mixer", "category": "Speakers", "dailyRate": 1000, "totalStock": 1},
            token=owner_tok,
        )
        self.assertEqual(st, 201)
        item_id = created["item"]["id"]

        d1 = (date.today() + timedelta(days=5)).isoformat()
        d2 = (date.today() + timedelta(days=7)).isoformat()

        # First booking succeeds with partial advance payment.
        st, b1 = self._req(
            "POST",
            "/api/bookings",
            {
                "itemId": item_id,
                "startDate": d1,
                "endDate": d2,
                "quantity": 1,
                "customerName": "Anita Rao",
                "customerPhone": "9876501234",
                "advanceAmount": 1000,
                "paymentMethod": "UPI",
            },
            token=cust_tok,
        )
        self.assertEqual(st, 201)
        self.assertTrue(b1["ownerNotified"])
        booking_id = b1["booking"]["id"]
        self.assertEqual(b1["booking"]["balanceDue"], 2000.0)
        self.assertEqual(b1["booking"]["paymentStatus"], "PARTIAL")

        # Overlapping booking MUST fail with 409.
        st2, conflict = self._req(
            "POST",
            "/api/bookings",
            {
                "itemId": item_id,
                "startDate": (date.today() + timedelta(days=6)).isoformat(),
                "endDate": (date.today() + timedelta(days=8)).isoformat(),
                "quantity": 1,
                "customerName": "Second User",
                "customerPhone": "9876509999",
            },
            token=cust_tok,
        )
        self.assertEqual(st2, 409)
        self.assertEqual(conflict["code"], "DOUBLE_BOOKING_PREVENTED")

        # Owner receives notification.
        st_n, notifs = self._req("GET", "/api/notifications/poll?sinceId=0", token=owner_tok)
        self.assertEqual(st_n, 200)
        self.assertTrue(any("Concert Mixer" in n["title"] for n in notifs["notifications"]))

        # Customer CANNOT check in a booking (RBAC).
        st_rbac, _ = self._req("POST", f"/api/bookings/{booking_id}/checkin", {"condition": "GOOD"}, token=cust_tok)
        self.assertEqual(st_rbac, 403)

        # Owner checks in & settles remaining balance -> stock released!
        st_in, returned = self._req(
            "POST",
            f"/api/bookings/{booking_id}/checkin",
            {"condition": "GOOD", "returnNotes": "Clean return", "settledAmount": 2000, "paymentMethod": "CASH"},
            token=owner_tok,
        )
        self.assertEqual(st_in, 200)
        self.assertEqual(returned["booking"]["status"], "RETURNED")
        self.assertEqual(returned["booking"]["paymentStatus"], "PAID")

        # Same dates are now bookable again!
        st3, _ = self._req(
            "POST",
            "/api/bookings",
            {
                "itemId": item_id,
                "startDate": d1,
                "endDate": d2,
                "quantity": 1,
                "customerName": "Third User",
                "customerPhone": "9876507777",
            },
            token=cust_tok,
        )
        self.assertEqual(st3, 201)

    def test_concurrent_race_allows_only_one_booking(self) -> None:
        owner_tok = self._login("owner@rentguard.local", self.owner_pw)
        cust_tok = self._login("customer@rentguard.local", self.demo_pw)
        _, created = self._req(
            "POST",
            "/api/items",
            {"sku": "RACE-1", "name": "Single Laser Projector", "category": "Lighting", "dailyRate": 900, "totalStock": 1},
            token=owner_tok,
        )
        item_id = created["item"]["id"]
        d = (date.today() + timedelta(days=10)).isoformat()

        def try_book(idx: int) -> int:
            status, _ = self._req(
                "POST",
                "/api/bookings",
                {
                    "itemId": item_id,
                    "startDate": d,
                    "endDate": d,
                    "quantity": 1,
                    "customerName": f"Racer {idx}",
                    "customerPhone": f"987650000{idx}",
                },
                token=cust_tok,
            )
            return status

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(try_book, range(6)))

        self.assertEqual(results.count(201), 1, f"Expected exactly 1 winner, got {results}")
        self.assertEqual(results.count(409), 5, f"Expected 5 blocked conflicts, got {results}")


if __name__ == "__main__":
    unittest.main()
