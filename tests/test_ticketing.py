import unittest
import gc
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock

from code.application import Application
from code.clock import Clock
from code.errors import AuthorizationError, ConflictError, ValidationError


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
        self.temp_directory.cleanup()

    def _create_published_activity(
        self, title, total_quota, start_delta_days=7
    ):
        activity = self.app.activities.create_draft(
            self.organizer["id"],
            {
                "title": title,
                "intro": "测试简介",
                "description": "测试详细介绍",
                "start_time": (
                    self.fixed + timedelta(days=start_delta_days)
                ).isoformat(),
                "end_time": (
                    self.fixed + timedelta(days=start_delta_days, hours=3)
                ).isoformat(),
                "sale_start_time": self.fixed.isoformat(),
                "location": "测试剧场",
                "total_quota": total_quota,
                "ticket_types": [
                    {"name": "标准票", "price": "100.00", "quota": total_quota}
                ],
            },
        )
        self.app.activities.submit_for_review(
            self.organizer["id"], activity["id"]
        )
        self.app.activities.review(
            self.admin["id"], activity["id"], "APPROVED", "通过"
        )
        self.app.activities.activate_due_sales()
        return activity

    def _callback(
        self,
        order_id: int,
        reference: str,
        succeeded: bool,
        amount_cents: int,
        timestamp: str | None = None,
    ):
        callback_timestamp = timestamp or self.app.clock.iso()
        signature = self.app.payments.callback_signature(
            order_id,
            reference,
            succeeded,
            amount_cents,
            callback_timestamp,
        )
        return self.app.orders.payment_callback(
            order_id,
            reference,
            succeeded,
            signature,
            callback_timestamp,
        )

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
        first = self._callback(
            order["id"], "gateway-ref-001", True, order["total_cents"]
        )
        second = self._callback(
            order["id"], "gateway-ref-001", True, order["total_cents"]
        )
        self.assertEqual(first["status"], "PAID")
        self.assertEqual(second["status"], "PAID")

    def test_payment_callback_rejects_invalid_signature(self):
        order = self.app.orders.create_order(
            self.buyer["id"],
            self.activity["id"],
            self.ticket_type_id,
            [{"name": "李明", "id_card": "110101199004040044"}],
        )
        timestamp = self.app.clock.iso()
        with self.assertRaises(ConflictError):
            self.app.orders.payment_callback(
                order["id"],
                "bad-signature-ref",
                True,
                "bad-signature",
                timestamp,
            )

    def test_payment_reference_cannot_pay_two_orders(self):
        other_activity = self._create_published_activity(
            "另一场测试活动", total_quota=1
        )
        first_order = self.app.orders.create_order(
            self.buyer["id"],
            self.activity["id"],
            self.ticket_type_id,
            [{"name": "李明", "id_card": "110101199004040044"}],
        )
        second_order = self.app.orders.create_order(
            self.buyer["id"],
            other_activity["id"],
            other_activity["ticket_types"][0]["id"],
            [{"name": "李明", "id_card": "110101199004040044"}],
        )
        self._callback(
            first_order["id"],
            "shared-ref",
            True,
            first_order["total_cents"],
        )

        with self.assertRaises(ConflictError):
            self._callback(
                second_order["id"],
                "shared-ref",
                True,
                second_order["total_cents"],
            )

        self.assertEqual(
            self.app.orders.get(self.buyer["id"], second_order["id"])["status"],
            "PENDING_PAYMENT",
        )

    def test_cancellation_records_refund_amount_per_ticket(self):
        activity = self._create_published_activity(
            "多人测试活动", total_quota=5, start_delta_days=4
        )
        order = self.app.orders.create_order(
            self.buyer["id"],
            activity["id"],
            activity["ticket_types"][0]["id"],
            [
                {"name": "李明", "id_card": "110101199004040044"},
                {"name": "王芳", "id_card": "110101199005050055"},
            ],
        )
        self.app.orders.pay(self.buyer["id"], order["id"])

        refund = Mock(wraps=self.app.payments.refund)
        self.app.payments.refund = refund
        self.app.activities.cancel(
            self.organizer["id"], activity["id"], "测试取消"
        )

        with self.app.database.transaction(write=False) as connection:
            refunds = connection.execute(
                """
                SELECT refund_cents FROM refund_records
                WHERE order_id = ? ORDER BY ticket_id
                """,
                (order["id"],),
            ).fetchall()
        self.assertEqual([row["refund_cents"] for row in refunds], [10000, 10000])
        refund.assert_called_once_with(order["id"], order["total_cents"])

    def test_organizer_penalty_uses_injected_clock(self):
        test_time = datetime(2020, 1, 1, tzinfo=timezone.utc)
        self.app.clock._provider = lambda: test_time
        with self.app.database.transaction() as connection:
            connection.execute(
                "UPDATE users SET penalty_until = ? WHERE id = ?",
                (
                    (test_time + timedelta(days=1)).isoformat(),
                    self.organizer["id"],
                ),
            )

        with self.assertRaises(ConflictError):
            self.app.activities.create_draft(
                self.organizer["id"],
                {
                    "title": "受限期间的活动",
                    "intro": "测试简介",
                    "description": "测试详细介绍",
                    "start_time": (self.fixed + timedelta(days=7)).isoformat(),
                    "end_time": (
                        self.fixed + timedelta(days=7, hours=3)
                    ).isoformat(),
                    "sale_start_time": self.fixed.isoformat(),
                    "location": "测试剧场",
                    "total_quota": 1,
                    "ticket_types": [
                        {"name": "标准票", "price": "100.00", "quota": 1}
                    ],
                },
            )

    def test_refund_rejects_invalid_reason_without_gateway_call(self):
        order = self.app.orders.create_order(
            self.buyer["id"],
            self.activity["id"],
            self.ticket_type_id,
            [{"name": "李明", "id_card": "110101199004040044"}],
        )
        paid = self.app.orders.pay(self.buyer["id"], order["id"])
        refund = Mock(wraps=self.app.payments.refund)
        self.app.payments.refund = refund

        with self.assertRaises(ValidationError):
            self.app.refunds.apply(
                self.buyer["id"], paid["tickets"][0]["id"], reason=123
            )

        refund.assert_not_called()

    def test_audit_log_requires_admin(self):
        with self.assertRaises(AuthorizationError):
            self.app.audit.list_logs(requester_id=self.buyer["id"])
        self.assertGreater(
            len(self.app.audit.list_logs(requester_id=self.admin["id"])), 0
        )

    def test_cancel_activity_refunds_waitlist_and_blocks_draw(self):
        order = self.app.orders.create_order(
            self.buyer["id"],
            self.activity["id"],
            self.ticket_type_id,
            [{"name": "李明", "id_card": "110101199004040044"}],
        )
        self.app.orders.pay(self.buyer["id"], order["id"])
        waiter = self.app.users.register(
            "waiter", "password123", "候补用户",
            "110101199005050055", "13800000005",
        )
        with self.app.database.transaction() as connection:
            connection.execute(
                "UPDATE ticket_types SET waitlist_stock = 1 WHERE id = ?",
                (self.ticket_type_id,),
            )
        entry = self.app.waitlist.join(
            waiter["id"],
            self.activity["id"],
            self.ticket_type_id,
            "候补用户",
            "110101199005050055",
        )
        refund = Mock(wraps=self.app.payments.refund)
        self.app.payments.refund = refund

        self.app.activities.cancel(
            self.organizer["id"], self.activity["id"], "测试取消", force=True
        )

        with self.app.database.transaction(write=False) as connection:
            waitlist_status = connection.execute(
                "SELECT status FROM waitlist_entries WHERE id = ?",
                (entry["id"],),
            ).fetchone()["status"]
        self.assertEqual(waitlist_status, "REFUNDED")
        self.assertEqual(refund.call_count, 2)
        with self.assertRaises(ConflictError):
            self.app.waitlist.draw(
                self.organizer["id"], self.activity["id"], self.ticket_type_id
            )

    def test_maintenance_closes_due_waitlist(self):
        order = self.app.orders.create_order(
            self.buyer["id"],
            self.activity["id"],
            self.ticket_type_id,
            [{"name": "李明", "id_card": "110101199004040044"}],
        )
        self.app.orders.pay(self.buyer["id"], order["id"])
        waiter = self.app.users.register(
            "waiter2", "password123", "候补用户二",
            "110101199006060066", "13800000006",
        )
        with self.app.database.transaction() as connection:
            connection.execute(
                "UPDATE ticket_types SET waitlist_stock = 1 WHERE id = ?",
                (self.ticket_type_id,),
            )
        entry = self.app.waitlist.join(
            waiter["id"],
            self.activity["id"],
            self.ticket_type_id,
            "候补用户二",
            "110101199006060066",
        )
        start = datetime.fromisoformat(self.activity["start_time"])
        self.app.clock._provider = lambda: start - timedelta(hours=2)

        result = self.app.maintenance()

        self.assertEqual(result["closed_waitlist"], 1)
        with self.app.database.transaction(write=False) as connection:
            status = connection.execute(
                "SELECT status FROM waitlist_entries WHERE id = ?",
                (entry["id"],),
            ).fetchone()["status"]
        self.assertEqual(status, "REFUNDED")

    def test_penalty_blocks_precreated_draft_and_quota_limit(self):
        draft = self.app.activities.create_draft(
            self.organizer["id"],
            {
                "title": "预建草稿",
                "intro": "测试简介",
                "description": "测试详细介绍",
                "start_time": (self.fixed + timedelta(days=8)).isoformat(),
                "end_time": (self.fixed + timedelta(days=8, hours=3)).isoformat(),
                "sale_start_time": self.fixed.isoformat(),
                "location": "测试剧场",
                "total_quota": 1,
                "ticket_types": [
                    {"name": "标准票", "price": "100.00", "quota": 1}
                ],
            },
        )
        with self.app.database.transaction() as connection:
            connection.execute(
                "UPDATE users SET penalty_until = ? WHERE id = ?",
                (
                    (self.fixed + timedelta(days=1)).isoformat(),
                    self.organizer["id"],
                ),
            )
        with self.assertRaises(ConflictError):
            self.app.activities.submit_for_review(
                self.organizer["id"], draft["id"]
            )

        with self.app.database.transaction() as connection:
            connection.execute(
                "UPDATE users SET penalty_until = NULL, quota_limit = 50 WHERE id = ?",
                (self.organizer["id"],),
            )
        with self.assertRaises(ConflictError):
            self.app.activities.create_draft(
                self.organizer["id"],
                {
                    "title": "超限活动",
                    "intro": "测试简介",
                    "description": "测试详细介绍",
                    "start_time": (self.fixed + timedelta(days=9)).isoformat(),
                    "end_time": (self.fixed + timedelta(days=9, hours=3)).isoformat(),
                    "sale_start_time": self.fixed.isoformat(),
                    "location": "测试剧场",
                    "total_quota": 100,
                    "ticket_types": [
                        {"name": "标准票", "price": "100.00", "quota": 100}
                    ],
                },
            )

    def test_refund_count_appeal_restores_purchase_eligibility(self):
        self.app.users.grant_role(self.checker["id"], "CUSTOMER_SERVICE")
        with self.app.database.transaction() as connection:
            connection.execute(
                "UPDATE users SET refund_count = 20 WHERE id = ?",
                (self.buyer["id"],),
            )
        appeal = self.app.risk.submit_appeal(self.buyer["id"], "申请恢复")
        self.app.risk.resolve_appeal(
            self.checker["id"], appeal["id"], True, "批准恢复"
        )
        with self.app.database.transaction(write=False) as connection:
            user = connection.execute(
                "SELECT refund_count, risk_status FROM users WHERE id = ?",
                (self.buyer["id"],),
            ).fetchone()
        self.assertEqual(user["refund_count"], 0)
        self.assertEqual(user["risk_status"], "NORMAL")

    def test_account_attendee_limit_across_orders(self):
        activity = self._create_published_activity(
            "跨订单名额限制", total_quota=5
        )
        ticket_type_id = activity["ticket_types"][0]["id"]
        self.app.orders.create_order(
            self.buyer["id"],
            activity["id"],
            ticket_type_id,
            [
                {"name": "甲", "id_card": "110101199005050055"},
                {"name": "乙", "id_card": "110101199006060066"},
                {"name": "丙", "id_card": "110101199007070077"},
            ],
        )
        with self.assertRaises(ConflictError):
            self.app.orders.create_order(
                self.buyer["id"],
                activity["id"],
                ticket_type_id,
                [{"name": "丁", "id_card": "110101199008080088"}],
            )

    def test_callback_timeout_late_success_is_refunded(self):
        order = self.app.orders.create_order(
            self.buyer["id"],
            self.activity["id"],
            self.ticket_type_id,
            [{"name": "李明", "id_card": "110101199004040044"}],
        )
        self.app.clock._provider = lambda: self.fixed + timedelta(minutes=16)
        callback = self._callback(
            order["id"],
            "late-ref",
            True,
            order["total_cents"],
        )
        self.assertEqual(callback["status"], "CANCELLED")
        with self.app.database.transaction(write=False) as connection:
            refund = connection.execute(
                """
                SELECT 1 FROM payment_transactions
                WHERE order_id = ? AND kind = 'REFUND' AND status = 'SUCCEEDED'
                """,
                (order["id"],),
            ).fetchone()
        self.assertIsNotNone(refund)

    def test_late_success_after_cancel_is_refunded(self):
        order = self.app.orders.create_order(
            self.buyer["id"],
            self.activity["id"],
            self.ticket_type_id,
            [{"name": "李明", "id_card": "110101199004040044"}],
        )
        self.app.orders.cancel_pending(self.buyer["id"], order["id"])
        callback = self._callback(
            order["id"],
            "cancel-late-ref",
            True,
            order["total_cents"],
        )
        self.assertEqual(callback["status"], "CANCELLED")
        with self.app.database.transaction(write=False) as connection:
            refund = connection.execute(
                """
                SELECT 1 FROM payment_transactions
                WHERE order_id = ? AND kind = 'REFUND' AND status = 'SUCCEEDED'
                """,
                (order["id"],),
            ).fetchone()
        self.assertIsNotNone(refund)

    def test_cannot_create_order_after_activity_end(self):
        self.app.clock._provider = lambda: datetime.fromisoformat(
            self.activity["end_time"]
        ) + timedelta(seconds=1)
        with self.assertRaises(ConflictError):
            self.app.orders.create_order(
                self.buyer["id"],
                self.activity["id"],
                self.ticket_type_id,
                [{"name": "李明", "id_card": "110101199004040044"}],
            )

    def test_waitlist_draw_requires_organizer_or_admin(self):
        order = self.app.orders.create_order(
            self.buyer["id"],
            self.activity["id"],
            self.ticket_type_id,
            [{"name": "李明", "id_card": "110101199004040044"}],
        )
        self.app.orders.pay(self.buyer["id"], order["id"])
        waiter = self.app.users.register(
            "waiter3", "password123", "候补用户三",
            "110101199009090099", "13800000009",
        )
        with self.app.database.transaction() as connection:
            connection.execute(
                "UPDATE ticket_types SET waitlist_stock = 1 WHERE id = ?",
                (self.ticket_type_id,),
            )
        self.app.waitlist.join(
            waiter["id"],
            self.activity["id"],
            self.ticket_type_id,
            "候补用户三",
            "110101199009090099",
        )
        with self.assertRaises(AuthorizationError):
            self.app.waitlist.draw(
                self.buyer["id"], self.activity["id"], self.ticket_type_id
            )
        result = self.app.waitlist.draw(
            self.organizer["id"], self.activity["id"], self.ticket_type_id
        )
        self.assertEqual(result["available"], 1)


if __name__ == "__main__":
    unittest.main()
