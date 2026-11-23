import unittest
import gc
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from event_ticketing.application import Application
from event_ticketing.clock import Clock
from event_ticketing.enums import TicketStatus
from event_ticketing.errors import ConflictError


class TicketingTests(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        self.fixed = datetime.now(timezone.utc).replace(microsecond=0)
        self.app = Application(
            Path(self.temp_directory.name) / "test.sqlite3",
            clock=Clock(lambda: self.fixed),
        )
        self.organizer = self.app.users.register(
            "organizer", "password123", "张老师",
            "110101199001010011", "13800000001",
        )
        self.admin = self.app.users.register(
            "admin", "password123", "平台管理员",
            "110101199002020022", "13800000002",
        )
        self.checker = self.app.users.register(
            "checker", "password123", "核销员",
            "110101199003030033", "13800000003",
        )
        self.buyer = self.app.users.register(
            "buyer", "password123", "李明",
            "110101199004040044", "13800000004",
        )
        self.app.users.grant_role(self.admin["id"], "ADMIN")
        self.app.users.grant_role(self.checker["id"], "CHECKER")
        self.activity = self.app.activities.create_draft(
            self.organizer["id"],
            {
                "title": "测试音乐会",
                "intro": "测试简介",
                "description": "测试详细介绍",
                "start_time": (self.fixed + timedelta(days=7)).isoformat(),
                "end_time": (self.fixed + timedelta(days=7, hours=3)).isoformat(),
                "sale_start_time": self.fixed.isoformat(),
                "location": "测试剧场",
                "total_quota": 1,
                "ticket_types": [
                    {"name": "标准票", "price": "100.00", "quota": 1}
                ],
            },
        )
        self.app.activities.submit_for_review(
            self.organizer["id"], self.activity["id"]
        )
        self.app.activities.review(
            self.admin["id"], self.activity["id"], "APPROVED", "通过"
        )
        self.app.activities.activate_due_sales()
        self.ticket_type_id = self.activity["ticket_types"][0]["id"]

    def tearDown(self):
        self.app.database.close()
        gc.collect()
        # Windows may keep SQLite handles briefly; keep the isolated temp directory
        # until the process exits rather than deleting it in a teardown window.

    def test_purchase_pay_duplicate_card_and_duplicate_card_block(self):
        order = self.app.orders.create_order(
            self.buyer["id"],
            self.activity["id"],
            self.ticket_type_id,
            [{"name": "李明", "id_card": "110101199004040044"}],
        )
        paid = self.app.orders.pay(self.buyer["id"], order["id"])
        self.assertEqual(paid["status"], "PAID")
        second = self.app.users.register(
            "buyer2", "password123", "王芳",
            "110101199005050055", "13800000005",
        )
        with self.assertRaises(ConflictError):
            self.app.orders.create_order(
                second["id"],
                self.activity["id"],
                self.ticket_type_id,
                [{"name": "李明", "id_card": "110101199004040044"}],
            )

    def test_organzier_cannot_buy_own_activity(self):
        with self.assertRaises(ConflictError):
            self.app.orders.create_order(
                self.organizer["id"],
                self.activity["id"],
                self.ticket_type_id,
                [{"name": "张老师", "id_card": "110101199001010011"}],
            )

    def test_verification_is_idempotent_after_first_success(self):
        order = self.app.orders.create_order(
            self.buyer["id"],
            self.activity["id"],
            self.ticket_type_id,
            [{"name": "李明", "id_card": "110101199004040044"}],
        )
        paid = self.app.orders.pay(self.buyer["id"], order["id"])
        ticket_id = paid["tickets"][0]["id"]
        first = self.app.verification.verify(
            self.checker["id"], ticket_id, "110101199004040044"
        )
        self.assertEqual(first["status"], "VERIFIED")
        with self.assertRaises(ConflictError):
            self.app.verification.verify(
                self.checker["id"], ticket_id, "110101199004040044"
            )

    def test_tiered_refund_full_then_daily_deduction(self):
        order = self.app.orders.create_order(
            self.buyer["id"],
            self.activity["id"],
            self.ticket_type_id,
            [{"name": "李明", "id_card": "110101199004040044"}],
        )
        paid = self.app.orders.pay(self.buyer["id"], order["id"])
        rate = self.app.refunds.calculate_deduction_rate(paid["paid_at"])
        self.assertEqual(rate, 0.0)

        self.app.clock._provider = lambda: self.fixed + timedelta(hours=25)
        rate = self.app.refunds.calculate_deduction_rate(paid["paid_at"])
        self.assertEqual(rate, 0.05)

    def test_payment_callback_is_idempotent(self):
        order = self.app.orders.create_order(
            self.buyer["id"],
            self.activity["id"],
            self.ticket_type_id,
            [{"name": "李明", "id_card": "110101199004040044"}],
        )
        first = self.app.orders.payment_callback(
            order["id"], "gateway-ref-001", True
        )
        second = self.app.orders.payment_callback(
            order["id"], "gateway-ref-001", True
        )
        self.assertEqual(first["status"], "PAID")
        self.assertEqual(second["status"], "PAID")


if __name__ == "__main__":
    unittest.main()
