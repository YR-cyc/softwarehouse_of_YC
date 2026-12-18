"""退票资格校验、梯次费用计算和库存回流候补池。"""

from datetime import timedelta
from typing import Any

from ..audit import AuditService
from ..clock import Clock
from ..database import Database
from ..enums import OrderStatus, TicketStatus
from ..errors import AuthorizationError, ConflictError, NotFoundError
from ..notifications import NotificationService
from ..payments import PaymentGateway
from ..services.users import UserService
from ..validation import optional_text, parse_datetime


class RefundService:
    REFUND_CUTOFF_BEFORE_START = timedelta(hours=2)
    FULL_REFUND_WINDOW = timedelta(hours=24)
    DAILY_DEDUCTION = 0.05
    MAX_DEDUCTION = 0.25

    def __init__(
        self,
        database: Database,
        clock: Clock,
        users: UserService,
        payments: PaymentGateway,
        notifications: NotificationService,
        audit: AuditService,
    ):
        self.database = database
        self.clock = clock
        self.users = users
        self.payments = payments
        self.notifications = notifications
        self.audit = audit

    def calculate_deduction_rate(self, paid_at: str) -> float:
        purchased = parse_datetime(paid_at, "支付时间")
        elapsed = self.clock.now() - purchased
        if elapsed <= self.FULL_REFUND_WINDOW:
            return 0.0
        completed_days = int(
            (elapsed - self.FULL_REFUND_WINDOW).total_seconds() // 86400
        ) + 1
        return min(completed_days * self.DAILY_DEDUCTION, self.MAX_DEDUCTION)

    def apply(self, user_id: int, ticket_id: int, reason: str = "") -> dict[str, Any]:
        explanation = optional_text(reason, "退票原因", 1000)
        with self.database.transaction() as connection:
            ticket = connection.execute(
                "SELECT * FROM tickets WHERE id = ?", (ticket_id,)
            ).fetchone()
            if ticket is None:
                raise NotFoundError("门票不存在")
            order = connection.execute(
                "SELECT * FROM orders WHERE id = ?", (ticket["order_id"],)
            ).fetchone()
            if order["user_id"] != user_id:
                raise AuthorizationError("只有购票账号可以申请退票")
            if order["status"] != OrderStatus.PAID.value:
                raise ConflictError("只有已支付订单可以申请退票")
            if ticket["status"] != TicketStatus.VALID.value:
                raise ConflictError("门票当前状态不能退票")
            activity = connection.execute(
                "SELECT * FROM activities WHERE id = ?", (ticket["activity_id"],)
            ).fetchone()
            start = parse_datetime(activity["start_time"], "活动开始时间")
            if self.clock.now() >= start - self.REFUND_CUTOFF_BEFORE_START:
                raise ConflictError("活动开始前两小时起不可退票")
            rate = self.calculate_deduction_rate(order["paid_at"])
            ticket_type = connection.execute(
                "SELECT price_cents FROM ticket_types WHERE id = ?",
                (ticket["ticket_type_id"],),
            ).fetchone()
            ticket_price = ticket_type["price_cents"]
            refund_cents = int(round(ticket_price * (1 - rate)))
            reference = self.payments.refund(order["id"], refund_cents)
            connection.execute(
                "UPDATE tickets SET status = ? WHERE id = ?",
                (TicketStatus.REFUNDED.value, ticket_id),
            )
            connection.execute(
                """
                UPDATE ticket_types SET waitlist_stock = waitlist_stock + 1
                WHERE id = ?
                """,
                (ticket["ticket_type_id"],),
            )
            cursor = connection.execute(
                """
                INSERT INTO refund_records
                    (order_id, ticket_id, user_id, apply_time, deduct_rate,
                     refund_cents, status, reason)
                VALUES (?, ?, ?, ?, ?, ?, 'DONE', ?)
                """,
                (
                    order["id"], ticket_id, user_id, self.clock.iso(),
                    rate, refund_cents, explanation,
                ),
            )
            refund_id = int(cursor.lastrowid)
            connection.execute(
                """
                INSERT INTO payment_transactions
                    (reference, order_id, kind, amount_cents, status, created_at)
                VALUES (?, ?, 'REFUND', ?, 'SUCCEEDED', ?)
                """,
                (reference, order["id"], refund_cents, self.clock.iso()),
            )
            remaining = connection.execute(
                """
                SELECT COUNT(*) AS count FROM tickets
                WHERE order_id = ? AND status IN (?, ?, ?)
                """,
                (
                    order["id"],
                    TicketStatus.VALID.value,
                    TicketStatus.VERIFIED.value,
                    TicketStatus.REFUNDING.value,
                ),
            ).fetchone()["count"]
            if remaining == 0:
                connection.execute(
                    "UPDATE orders SET status = ? WHERE id = ?",
                    (OrderStatus.REFUNDED.value, order["id"]),
                )
            connection.execute(
                "UPDATE users SET refund_count = refund_count + 1 WHERE id = ?",
                (user_id,),
            )
            self.notifications.enqueue(
                connection, user_id, "退票退款完成",
                f"门票 {ticket_id} 已退款，退款金额 {refund_cents / 100:.2f} 元。",
            )
            self.audit.record(
                connection, user_id, "TICKET_REFUNDED",
                f"ticket:{ticket_id}", "SUCCESS", f"refund_record:{refund_id}",
            )
            return {
                "refund_id": refund_id,
                "ticket_id": ticket_id,
                "order_id": order["id"],
                "deduct_rate": rate,
                "refund_amount": f"{refund_cents / 100:.2f}",
                "status": "DONE",
            }

    def list_for_user(self, user_id: int, limit: int = 100) -> list[dict[str, Any]]:
        with self.database.transaction(write=False) as connection:
            rows = connection.execute(
                """
                SELECT id, order_id, ticket_id, apply_time, deduct_rate,
                       refund_cents, status, reason
                FROM refund_records WHERE user_id = ?
                ORDER BY id DESC LIMIT ?
                """,
                (user_id, min(max(limit, 1), 200)),
            ).fetchall()
            return [
                {**dict(row), "refund_amount": f"{row['refund_cents'] / 100:.2f}"}
                for row in rows
            ]
