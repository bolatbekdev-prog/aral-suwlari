"""End-to-end tests for phone masking, HUMO/VISA cards, courier recovery, and stats."""

import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from openpyxl import load_workbook

from config import Settings
from miniapp.server import MiniApp
from payments import get_active_cards, upsert_payment_card
from reports import summary_stats, workbook
from routing import LOCAL
from telephony import get_proxy_call_info


class UpgradeScenariosTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.settings = Settings(
            token="123456:ABCDEFGHIJKLMNOPQRSTUVWXYZ",
            admin_id=1,
            database_path=Path(self.tmp.name) / "test.sqlite3",
        )
        self.app = MiniApp(self.settings, demo=False)
        self.store = self.app.connection()
        self.addCleanup(self.store.close)
        for uid, name, phone in (
            (1, "Admin", "+998901111111"),
            (2, "Courier A", "+998902222222"),
            (3, "Courier B", "+998903333333"),
            (10, "Customer", "+998909998877"),
        ):
            self.store.track_user(user_id=uid, chat_id=uid, full_name=name, username=None)
            with self.store.db:
                self.store.db.execute("UPDATE users SET phone=? WHERE user_id=?", (phone, uid))
        self.store.add_role(2, "courier")
        self.store.add_role(3, "courier")

    def place(self, key: str, liters: int, handled: int, plain: int) -> int:
        res = self.app.api(
            self.store,
            {"id": 10},
            "POST",
            "/api/orders",
            {},
            {
                "name": "Customer",
                "phone": "+998909998877",
                "liters": liters,
                "quantity": 1,
                "bottle": 0,
                "new_bottles": [handled, plain],
                "slot": "now",
                "payment": "cash",
                "address": "Nukus, Test 1",
                "request_id": key,
            },
        )
        return res["id"]

    def test_combined_orders_and_pricing(self):
        oid_own = self.place("req-own-000000001", 40, 0, 0)
        oid_new = self.place("req-new-000000002", 20, 1, 0)
        oid_plain2 = self.place("req-pln-000000004", 40, 0, 2)
        oid_mix = self.place("req-mix-000000003", 60, 1, 1)
        orders = {o["id"]: o for o in self.app.api(self.store, {"id": 1}, "GET", "/api/orders", {"view": "admin"}, {})["orders"]}
        self.assertEqual(orders[oid_own]["water_cost"] + orders[oid_own]["bottle_cost"], 16000)
        self.assertEqual(orders[oid_new]["water_cost"] + orders[oid_new]["bottle_cost"], 60000)
        self.assertEqual(orders[oid_plain2]["water_cost"] + orders[oid_plain2]["bottle_cost"], 80000)
        self.assertEqual(orders[oid_mix]["water_cost"] + orders[oid_mix]["bottle_cost"], 108000)

    def test_courier_and_admin_both_see_customer_phone(self):
        oid = self.place("req-sec-000000001", 20, 0, 0)
        self.assertTrue(self.store.claim_order(oid, 2))
        courier_orders = self.app.api(self.store, {"id": 2}, "GET", "/api/orders", {"view": "courier"}, {})["orders"]
        admin_orders = self.app.api(self.store, {"id": 1}, "GET", "/api/orders", {"view": "admin"}, {})["orders"]
        self.assertEqual(courier_orders[0]["phone"], "+998909998877")
        self.assertEqual(admin_orders[0]["phone"], "+998909998877")

    def test_courier_phone_search_and_reactivation_and_no_double_accept(self):
        found = self.app.api(self.store, {"id": 1}, "GET", "/api/couriers/search", {"phone": "90 222 22 22"}, {})
        self.assertEqual(found["user"]["user_id"], 2)
        oid = self.place("req-dup-000000001", 20, 0, 0)
        self.assertTrue(self.store.claim_order(oid, 2))
        self.assertFalse(self.store.claim_order(oid, 3))
        # Simulate stuck cooldown on courier 3
        with self.store.db:
            self.store.db.execute("INSERT OR REPLACE INTO offer_cooldowns VALUES(?,?,?)", (oid, 3, time.time() + 999))
        res = self.app.api(self.store, {"id": 1}, "POST", "/api/couriers/3/reactivate", {}, {})
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "free")

    def test_cards_management_humo_and_visa(self):
        upsert_payment_card(self.store.db, "VISA", "4242424242424242", "Aral Test", True)
        cards = get_active_cards(self.store.db)
        networks = {c["network"] for c in cards}
        self.assertIn("HUMO", networks)
        self.assertIn("VISA", networks)
        res = self.app.api(
            self.store,
            {"id": 1},
            "POST",
            "/api/cards",
            {},
            {"network": "HUMO", "number": "9860 1111 2222 3333", "owner": "Aral Suwlari", "active": True},
        )
        self.assertTrue(res["ok"])
        humo = next(c for c in res["cards"] if c["network"] == "HUMO")
        self.assertEqual(humo["number"], "9860 1111 2222 3333")

    def test_excel_stats_and_legacy_missing_price_fallback(self):
        oid = self.place("req-rep-000000001", 40, 0, 0)
        self.assertTrue(self.store.claim_order(oid, 2))
        self.assertTrue(self.store.mark_arrived(oid, 2))
        with self.store.db:
            self.store.db.execute("DELETE FROM order_prices WHERE order_id=?", (oid,))
            self.store.db.execute("INSERT INTO handoffs VALUES(?,?)", (oid, time.time()))
        stats = summary_stats(self.store)
        self.assertEqual(stats["delivered_today"], 1)
        self.assertEqual(stats["delivered_total"], 1)
        self.assertEqual(stats["liters_today"], 40.0)
        day = datetime.now(LOCAL).replace(hour=0, minute=0, second=0, microsecond=0)
        book = load_workbook(workbook(self.store, None, day, day + timedelta(days=1)), data_only=False)
        self.assertEqual(book["Улыўма"].cell(book["Улыўма"].max_row, 3).value, 1)
        self.assertEqual(book["Буйыртпалар"]["H2"].value, 16000)


if __name__ == "__main__":
    unittest.main()
