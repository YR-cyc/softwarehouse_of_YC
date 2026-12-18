"""候补登记、退票库存抽签与未中签退款。"""

import secrets
from datetime import timedelta
from typing import Any

from ..audit import AuditService
from ..clock import Clock
from ..database import Database
from ..enums import (
    ActivityStatus,
    OrderStatus,
    StaffRole,
    TicketStatus,
    WaitlistStatus,
)
from ..errors import (
    AuthorizationError,
    ConflictError,
    NotFoundError,
    ValidationError,
)
from ..notifications import NotificationService
from ..payments import PaymentGateway
from ..services.risk import RiskControlService
from ..services.users import UserService
from ..validation import parse_datetime, validate_id_card


class WaitlistService:
    CUTOFF_BEFORE_START = timedelta(hours=2)

    def __init__(
        self,
        database: Database,
        clock: Clock,
        users: UserService,
        risk: RiskControlService,
        payments: PaymentGateway,
        notifications: NotificationService,
        audit: AuditService,
    ):
        self.database = database
        self.clock = clock
        self.users = users
        self.risk = risk
        self.payments = payments
        self.notifications = notifications
        self.audit = audit

    def join(
        self,
        user_id: int,
        activity_id: int,
        ticket_type_id: int,
        attendee_name: str,
        attendee_id_card: str,
    ) -> dict[str, Any]:
        name = attendee_name.strip() if isinstance(attendee_name, str) else ""
        if not name or len(name) > 100:
            raise ValidationError("观演人姓名不能为空且不能超过100个字符")
        card = validate_id_card(attendee_id_card)
        with self.database.transaction() as connection:
            user = self.users.get_by_id(connection, user_id)
            if not user["verified"]:
                raise ConflictError("完成实名认证后才能候补")
            self.risk.precheck(connection, user_id)
            activity = connection.execute(
                "SELECT * FROM activities WHERE id = ?", (activity_id,)
            ).fetchone()
            if activity is None:
                raise NotFoundError("活动不存在")
            if activity["organizer_id"] == user_id:
                raise ConflictError("不能为自己发起的活动候补")
            if activity["status"] not in (
                ActivityStatus.PUBLISHED.value,
                ActivityStatus.ON_SALE.value,
            ):
                raise ConflictError("活动当前不开放候补")
            self._ensure_before_cutoff(activity)
            ticket_type = connection.execute(
                """
                SELECT * FROM ticket_types WHERE id = ? AND activity_id = ?
                """,
                (ticket_type_id, activity_id),
            ).fetchone()
            if ticket_type is None:
                raise NotFoundError("票种不存在")
            if ticket_type["remaining"] > 0:
                raise ConflictError("尚有公开库存时不能加入候补")
            existing_ticket = connection.execute(
                """
                SELECT 1 FROM tickets WHERE activity_id = ? AND attendee_id_card = ?
                AND status IN (?, ?, ?) LIMIT 1
                """,
                (
                    activity_id,
                    card,
                    TicketStatus.VALID.value,
                    TicketStatus.VERIFIED.value,
                    TicketStatus.REFUNDING.value,
                ),
            ).fetchone()
            if existing_ticket:
                raise ConflictError("该身份证已有本活动有效票")
            existing_entry = connection.execute(
                """
                SELECT 1 FROM waitlist_entries WHERE activity_id = ?
                AND attendee_id_card = ? AND status = ? LIMIT 1
                """,
                (activity_id, card, WaitlistStatus.WAITING.value),
            ).fetchone()
            if existing_entry:
                raise ConflictError("该身份证已有待处理的候补申请")
            reference = self.payments.charge(-1, ticket_type["price_cents"])
            cursor = connection.execute(
                """
                INSERT INTO waitlist_entries
                    (activity_id, ticket_type_id, user_id, attendee_name,
                     attendee_id_card, prepaid_cents, status, join_time,
                     payment_reference)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    activity_id,
                    ticket_type_id,
                    user_id,
                    name,
                    card,
                    ticket_type["price_cents"],
                    WaitlistStatus.WAITING.value,
                    self.clock.iso(),
                    reference,
                ),
            )
            entry_id = int(cursor.lastrowid)
            connection.execute(
                """
                INSERT INTO payment_transactions
                    (reference, order_id, waitlist_entry_id, kind, amount_cents,
                     status, created_at)
                VALUES (?, NULL, ?, 'WAITLIST_CHARGE', ?, 'SUCCEEDED', ?)
                """,
                (reference, entry_id, ticket_type["price_cents"], self.clock.iso()),
            )
            self.audit.record(
                connection, user_id, "WAITLIST_JOINED",
                f"waitlist:{entry_id}", "SUCCESS",
            )
            return self._get_entry(connection, entry_id)

    def draw(
        self,
        operator_id: int,
        activity_id: int,
        ticket_type_id: int,
    ) -> dict[str, Any]:
        with self.database.transaction() as connection:
            activity = connection.execute(
                "SELECT * FROM activities WHERE id = ?", (activity_id,)
            ).fetchone()
            if activity is None:
                raise NotFoundError("活动不存在")
            if activity["status"] not in (
                ActivityStatus.PUBLISHED.value,
                ActivityStatus.ON_SALE.value,
            ):
                raise ConflictError("活动当前不允许候补抽签")
            if (
                activity["organizer_id"] != operator_id
                and not self.users.has_role(
                    connection, operator_id, StaffRole.ADMIN
                )
            ):
                raise AuthorizationError("只有活动发起者或平台管理员可以抽签")
            self._ensure_before_cutoff(activity)
            ticket_type = connection.execute(
                """
                SELECT * FROM ticket_types WHERE id = ? AND activity_id = ?
                """,
                (ticket_type_id, activity_id),
            ).fetchone()
            if ticket_type is None:
                raise NotFoundError("票种不存在")
            candidates = connection.execute(
                """
                SELECT * FROM waitlist_entries
                WHERE activity_id = ? AND ticket_type_id = ? AND status = ?
                ORDER BY join_time, id
                """,
                (activity_id, ticket_type_id, WaitlistStatus.WAITING.value),
            ).fetchall()
            available = min(ticket_type["waitlist_stock"], len(candidates))
            winners = secrets.SystemRandom().sample(list(candidates), available)
            winner_ids = {row["id"] for row in winners}
            for entry in winners:
                self._create_winning_order(connection, entry, activity_id, ticket_type_id)
            connection.execute(
                """
                UPDATE ticket_types SET waitlist_stock = waitlist_stock - ?
                WHERE id = ?
                """,
                (available, ticket_type_id),
            )
            self.audit.record(
                connection, operator_id, "WAITLIST_DRAW",
                f"activity:{activity_id}/ticket-type:{ticket_type_id}",
                "SUCCESS", f"winners={available}",
            )
            return {
                "activity_id": activity_id,
                "ticket_type_id": ticket_type_id,
                "available": available,
                "winner_entry_ids": sorted(winner_ids),
                "waiting": len(candidates) - available,
            }

    def close_and_refund_losers(self, activity_id: int) -> int:
        with self.database.transaction() as connection:
            activity = connection.execute(
                "SELECT * FROM activities WHERE id = ?", (activity_id,)
            ).fetchone()
            if activity is None:
                raise NotFoundError("活动不存在")
            cutoff = parse_datetime(activity["start_time"], "活动开始时间") - self.CUTOFF_BEFORE_START
            if self.clock.now() < cutoff:
                raise ConflictError("尚未到候补截止时间")
            rows = connection.execute(
                """
                SELECT * FROM waitlist_entries
                WHERE activity_id = ? AND status = ?
                ORDER BY id
                """,
                (activity_id, WaitlistStatus.WAITING.value),
            ).fetchall()
            for entry in rows:
                reference = self.payments.refund(-1, entry["prepaid_cents"])
                connection.execute(
                    """
                    UPDATE waitlist_entries SET status = ? WHERE id = ?
                    """,
                    (WaitlistStatus.REFUNDED.value, entry["id"]),
                )
                connection.execute(
                    """
                    INSERT INTO payment_transactions
                        (reference, order_id, waitlist_entry_id, kind, amount_cents,
                         status, created_at)
                    VALUES (?, NULL, ?, 'WAITLIST_REFUND', ?, 'SUCCEEDED', ?)
                    """,
                    (reference, entry["id"], entry["prepaid_cents"], self.clock.iso()),
                )
                self.notifications.enqueue(
                    connection,
                    entry["user_id"],
                    "候补未中签退款",
                    f"候补申请 {entry['id']} 未中签，预付款将原路退回。",
                )
            self.audit.record(
                connection, None, "WAITLIST_CLOSED",
                f"activity:{activity_id}", "SUCCESS", f"refunded={len(rows)}",
            )
            return len(rows)

    def close_due_losers(self) -> int:
        cutoff = (
            self.clock.now() + self.CUTOFF_BEFORE_START
        ).isoformat()
        with self.database.transaction(write=False) as connection:
            rows = connection.execute(
                """
                SELECT DISTINCT w.activity_id
                FROM waitlist_entries w JOIN activities a ON a.id = w.activity_id
                WHERE w.status = ? AND a.start_time <= ?
                """,
                (WaitlistStatus.WAITING.value, cutoff),
            ).fetchall()
        return sum(
            self.close_and_refund_losers(row["activity_id"]) for row in rows
        )

    def list_for_user(self, user_id: int, limit: int = 100) -> list[dict[str, Any]]:
        with self.database.transaction(write=False) as connection:
            rows = connection.execute(
                """
                SELECT id FROM waitlist_entries WHERE user_id = ?
                ORDER BY id DESC LIMIT ?
                """,
                (user_id, min(max(limit, 1), 200)),
            ).fetchall()
            return [self._get_entry(connection, row["id"]) for row in rows]

    def _create_winning_order(
        self,
        connection: Any,
        entry: Any,
        activity_id: int,
        ticket_type_id: int,
    ) -> None:
        cursor = connection.execute(
            """
            INSERT INTO orders
                (user_id, activity_id, status, total_cents, payment_reference,
                 created_at, paid_at, source)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'WAITLIST')
            """,
            (
                entry["user_id"],
                activity_id,
                OrderStatus.PAID.value,
                entry["prepaid_cents"],
                entry["payment_reference"],
                self.clock.iso(),
                self.clock.iso(),
            ),
        )
        order_id = int(cursor.lastrowid)
        connection.execute(
            """
            INSERT INTO tickets
                (order_id, activity_id, ticket_type_id, attendee_name,
                 attendee_id_card, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                order_id, activity_id, ticket_type_id, entry["attendee_name"],
                entry["attendee_id_card"], TicketStatus.VALID.value, self.clock.iso(),
            ),
        )
        connection.execute(
            "UPDATE waitlist_entries SET status = ?, order_id = ? WHERE id = ?",
            (WaitlistStatus.WIN.value, order_id, entry["id"]),
        )
        self.notifications.enqueue(
            connection, entry["user_id"], "候补中签",
            f"候补申请 {entry['id']} 已中签，电子票已生成。",
        )

    def _ensure_before_cutoff(self, activity: Any) -> None:
        cutoff = parse_datetime(activity["start_time"], "活动开始时间") - self.CUTOFF_BEFORE_START
        if self.clock.now() >= cutoff:
            raise ConflictError("候补已于活动开始前两小时截止")

    def _get_entry(self, connection: Any, entry_id: int) -> dict[str, Any]:
        row = connection.execute(
            "SELECT * FROM waitlist_entries WHERE id = ?", (entry_id,)
        ).fetchone()
        if row is None:
            raise NotFoundError("候补记录不存在")
        return dict(row)
