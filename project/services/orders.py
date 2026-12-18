"""购票下单、支付回调、订单查询和超时关闭服务。"""

import json
import sqlite3
from datetime import timedelta
from typing import Any

from ..audit import AuditService
from ..clock import Clock
from ..database import Database
from ..enums import ActivityStatus, OrderStatus, StaffRole, TicketStatus
from ..errors import AuthorizationError, ConflictError, NotFoundError, ValidationError
from ..payments import PaymentGateway
from ..services.risk import RiskControlService
from ..services.users import UserService
from ..validation import parse_datetime, validate_id_card


class OrderService:
    MAX_TICKETS_PER_ORDER = 3
    PAYMENT_TIMEOUT_SECONDS = 15 * 60

    def __init__(
        self,
        database: Database,
        clock: Clock,
        users: UserService,
        risk: RiskControlService,
        payments: PaymentGateway,
        audit: AuditService,
    ):
        self.database = database
        self.clock = clock
        self.users = users
        self.risk = risk
        self.payments = payments
        self.audit = audit

    def create_order(
        self,
        user_id: int,
        activity_id: int,
        ticket_type_id: int,
        attendees: list[dict[str, str]],
    ) -> dict[str, Any]:
        self._validate_attendees(attendees)
        try:
            with self.database.transaction() as connection:
                user = self.users.get_by_id(connection, user_id)
                if not user["verified"]:
                    raise ConflictError("完成实名认证后才能购票")
                self.risk.precheck(connection, user_id)
                activity = connection.execute(
                    "SELECT * FROM activities WHERE id = ?", (activity_id,)
                ).fetchone()
                if activity is None:
                    raise NotFoundError("活动不存在")
                if activity["organizer_id"] == user_id:
                    raise ConflictError("不能购买自己发起的活动")
                self._ensure_on_sale(connection, activity)
                ticket_type = connection.execute(
                    """
                    SELECT * FROM ticket_types WHERE id = ? AND activity_id = ?
                    """,
                    (ticket_type_id, activity_id),
                ).fetchone()
                if ticket_type is None:
                    raise NotFoundError("票种不存在")
                if ticket_type["remaining"] < len(attendees):
                    raise ConflictError("票量不足，请尝试候补")
                unique_cards = {validate_id_card(item.get("id_card")) for item in attendees}
                if len(unique_cards) != len(attendees):
                    raise ValidationError("同一订单不能重复填写同一身份证")
                existing_attendee_count = connection.execute(
                    """
                    SELECT COUNT(DISTINCT t.attendee_id_card) AS count
                    FROM tickets t JOIN orders o ON o.id = t.order_id
                    WHERE o.user_id = ? AND t.activity_id = ?
                    AND o.status IN (?, ?)
                    AND t.status IN (?, ?, ?)
                    """,
                    (
                        user_id,
                        activity_id,
                        OrderStatus.PENDING_PAYMENT.value,
                        OrderStatus.PAID.value,
                        TicketStatus.VALID.value,
                        TicketStatus.VERIFIED.value,
                        TicketStatus.REFUNDING.value,
                    ),
                ).fetchone()["count"]
                if (
                    existing_attendee_count + len(unique_cards)
                    > self.MAX_TICKETS_PER_ORDER
                ):
                    raise ConflictError("一个账号最多同时为三位不同身份证购票")
                placeholders = ",".join("?" for _ in unique_cards)
                duplicate = connection.execute(
                    f"""
                    SELECT attendee_id_card FROM tickets
                    WHERE activity_id = ? AND status IN (?, ?, ?)
                    AND attendee_id_card IN ({placeholders}) LIMIT 1
                    """,
                    (
                        activity_id,
                        TicketStatus.VALID.value,
                        TicketStatus.VERIFIED.value,
                        TicketStatus.REFUNDING.value,
                        *unique_cards,
                    ),
                ).fetchone()
                if duplicate:
                    raise ConflictError("该身份证在本活动已有有效票")
                connection.execute(
                    "UPDATE ticket_types SET remaining = remaining - ? WHERE id = ?",
                    (len(attendees), ticket_type_id),
                )
                total_cents = ticket_type["price_cents"] * len(attendees)
                cursor = connection.execute(
                    """
                    INSERT INTO orders
                        (user_id, activity_id, status, total_cents, created_at, source)
                    VALUES (?, ?, ?, ?, ?, 'PURCHASE')
                    """,
                    (
                        user_id,
                        activity_id,
                        OrderStatus.PENDING_PAYMENT.value,
                        total_cents,
                        self.clock.iso(),
                    ),
                )
                order_id = int(cursor.lastrowid)
                for attendee in attendees:
                    connection.execute(
                        """
                        INSERT INTO tickets
                            (order_id, activity_id, ticket_type_id, attendee_name,
                             attendee_id_card, status, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            order_id,
                            activity_id,
                            ticket_type_id,
                            attendee["name"].strip(),
                            validate_id_card(attendee["id_card"]),
                            TicketStatus.VALID.value,
                            self.clock.iso(),
                        ),
                    )
                self.audit.record(
                    connection, user_id, "ORDER_CREATED",
                    f"order:{order_id}", "PENDING_PAYMENT",
                )
                return self._order_dict(connection, order_id)
        except sqlite3.IntegrityError as exc:
            if "UNIQUE constraint failed" in str(exc):
                raise ConflictError("该身份证在本活动已有有效票") from exc
            raise

    def pay(self, user_id: int, order_id: int, idempotency_key: str | None = None) -> dict[str, Any]:
        key = (idempotency_key or "").strip()
        if key and len(key) > 200:
            raise ValidationError("幂等键长度不能超过200")
        with self.database.transaction() as connection:
            order = self._get_order(connection, order_id)
            self._assert_order_owner(order, user_id)
            if order["status"] == OrderStatus.PAID.value:
                return self._order_dict(connection, order_id)
            if order["status"] != OrderStatus.PENDING_PAYMENT.value:
                raise ConflictError("订单当前状态不能支付")
            if key:
                previous = connection.execute(
                    "SELECT operation, response_json FROM idempotency_keys WHERE key = ?",
                    (key,),
                ).fetchone()
                if previous:
                    if previous["operation"] != f"PAY_ORDER:{order_id}":
                        raise ConflictError("幂等键已用于其他操作")
                    return json.loads(previous["response_json"])
            if self._payment_expired(order):
                self._close_order(connection, order_id)
                raise ConflictError("订单已超时关闭")
            reference = self.payments.charge(order_id, order["total_cents"])
            connection.execute(
                """
                UPDATE orders SET status = ?, payment_reference = ?, paid_at = ?
                WHERE id = ? AND status = ?
                """,
                (
                    OrderStatus.PAID.value,
                    reference,
                    self.clock.iso(),
                    order_id,
                    OrderStatus.PENDING_PAYMENT.value,
                ),
            )
            connection.execute(
                """
                INSERT INTO payment_transactions
                    (reference, order_id, kind, amount_cents, status, created_at)
                VALUES (?, ?, 'CHARGE', ?, 'SUCCEEDED', ?)
                """,
                (reference, order_id, order["total_cents"], self.clock.iso()),
            )
            self.audit.record(
                connection, user_id, "ORDER_PAID",
                f"order:{order_id}", "SUCCESS",
            )
            result = self._order_dict(connection, order_id)
            if key:
                connection.execute(
                    """
                    INSERT INTO idempotency_keys(key, operation, response_json, created_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (key, f"PAY_ORDER:{order_id}", json.dumps(result), self.clock.iso()),
                )
            return result

    def payment_callback(
        self,
        order_id: int,
        payment_reference: str,
        succeeded: bool,
        callback_signature: str,
        callback_timestamp: str,
    ) -> dict[str, Any]:
        reference = payment_reference.strip()
        if not reference:
            raise ValidationError("支付渠道交易号不能为空")
        if not isinstance(callback_signature, str) or not callback_signature:
            raise ValidationError("支付回调签名不能为空")
        timestamp = parse_datetime(callback_timestamp, "支付回调时间戳")
        age = abs((self.clock.now() - timestamp).total_seconds())
        if age > 300:
            raise ValidationError("支付回调时间戳已过期")
        with self.database.transaction() as connection:
            order = self._get_order(connection, order_id)
            if not self.payments.verify_callback(
                order_id,
                reference,
                succeeded,
                order["total_cents"],
                callback_timestamp,
                callback_signature,
            ):
                raise ConflictError("支付回调签名验证失败")
            existing_transaction = connection.execute(
                """
                SELECT order_id, kind FROM payment_transactions
                WHERE reference = ?
                """,
                (reference,),
            ).fetchone()
            if existing_transaction and (
                existing_transaction["order_id"] != order_id
                or existing_transaction["kind"] != "CHARGE"
            ):
                raise ConflictError("支付渠道交易号已绑定其他交易")
            if order["status"] == OrderStatus.PAID.value:
                if order["payment_reference"] != reference:
                    raise ConflictError("订单已由其他支付交易完成")
                return self._order_dict(connection, order_id)
            if order["status"] != OrderStatus.PENDING_PAYMENT.value:
                if succeeded:
                    return self._refund_late_success(
                        connection, order, reference
                    )
                raise ConflictError("订单当前状态不能接收支付回调")
            if self._payment_expired(order):
                self._close_order(connection, order_id)
                if succeeded:
                    return self._refund_late_success(
                        connection, order, reference
                    )
                raise ConflictError("订单已超时关闭")
            if succeeded:
                connection.execute(
                    """
                    UPDATE orders SET status = ?, payment_reference = ?, paid_at = ?
                    WHERE id = ?
                    """,
                    (OrderStatus.PAID.value, reference, self.clock.iso(), order_id),
                )
                connection.execute(
                    """
                    INSERT OR IGNORE INTO payment_transactions
                        (reference, order_id, kind, amount_cents, status, created_at)
                    VALUES (?, ?, 'CHARGE', ?, 'SUCCEEDED', ?)
                    """,
                    (reference, order_id, order["total_cents"], self.clock.iso()),
                )
            else:
                self._close_order(connection, order_id)
            self.audit.record(
                connection, None, "PAYMENT_CALLBACK",
                f"order:{order_id}", "SUCCESS" if succeeded else "FAILED",
            )
            return self._order_dict(connection, order_id)

    def cancel_pending(self, user_id: int, order_id: int) -> dict[str, Any]:
        with self.database.transaction() as connection:
            order = self._get_order(connection, order_id)
            self._assert_order_owner(order, user_id)
            if order["status"] != OrderStatus.PENDING_PAYMENT.value:
                raise ConflictError("只有待支付订单可以取消")
            self._close_order(connection, order_id)
            self.audit.record(
                connection, user_id, "ORDER_CANCELLED",
                f"order:{order_id}", "SUCCESS",
            )
            return self._order_dict(connection, order_id)

    def close_expired_orders(self) -> int:
        cutoff = (
            self.clock.now() - timedelta(seconds=self.PAYMENT_TIMEOUT_SECONDS)
        ).isoformat()
        with self.database.transaction() as connection:
            rows = connection.execute(
                "SELECT id FROM orders WHERE status = ? AND created_at < ?",
                (OrderStatus.PENDING_PAYMENT.value, cutoff),
            ).fetchall()
            for row in rows:
                self._close_order(connection, row["id"])
            return len(rows)

    def list_for_user(self, user_id: int, limit: int = 100) -> list[dict[str, Any]]:
        with self.database.transaction(write=False) as connection:
            rows = connection.execute(
                "SELECT id FROM orders WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                (user_id, min(max(limit, 1), 200)),
            ).fetchall()
            return [self._order_dict(connection, row["id"]) for row in rows]

    def get(self, requester_id: int, order_id: int) -> dict[str, Any]:
        with self.database.transaction(write=False) as connection:
            order = self._get_order(connection, order_id)
            if order["user_id"] != requester_id and not self.users.has_role(
                connection, requester_id, StaffRole.ADMIN
            ):
                raise AuthorizationError("无权查看此订单")
            return self._order_dict(connection, order_id)

    def _ensure_on_sale(self, connection: Any, activity: Any) -> None:
        end_time = parse_datetime(activity["end_time"], "活动结束时间")
        if self.clock.now() >= end_time:
            raise ConflictError("活动已结束")
        if activity["status"] == ActivityStatus.PUBLISHED.value:
            sale_time = parse_datetime(activity["sale_start_time"], "开票时间")
            if sale_time > self.clock.now():
                raise ConflictError("尚未到开票时间")
            connection.execute(
                "UPDATE activities SET status = ? WHERE id = ?",
                (ActivityStatus.ON_SALE.value, activity["id"]),
            )
            return
        if activity["status"] != ActivityStatus.ON_SALE.value:
            raise ConflictError("活动当前不在售票状态")

    def _payment_expired(self, order: Any) -> bool:
        created = parse_datetime(order["created_at"], "订单创建时间")
        return (
            self.clock.now() - created
        ).total_seconds() > self.PAYMENT_TIMEOUT_SECONDS

    def _refund_late_success(
        self,
        connection: Any,
        order: Any,
        reference: str,
    ) -> dict[str, Any]:
        existing_refund = connection.execute(
            """
            SELECT 1 FROM payment_transactions
            WHERE order_id = ? AND kind = 'REFUND' AND status = 'SUCCEEDED'
            LIMIT 1
            """,
            (order["id"],),
        ).fetchone()
        if existing_refund:
            return self._order_dict(connection, order["id"])
        connection.execute(
            """
            INSERT OR IGNORE INTO payment_transactions
                (reference, order_id, kind, amount_cents, status, created_at)
            VALUES (?, ?, 'CHARGE', ?, 'SUCCEEDED', ?)
            """,
            (reference, order["id"], order["total_cents"], self.clock.iso()),
        )
        refund_reference = self.payments.refund(order["id"], order["total_cents"])
        connection.execute(
            """
            INSERT INTO payment_transactions
                (reference, order_id, kind, amount_cents, status, created_at)
            VALUES (?, ?, 'REFUND', ?, 'SUCCEEDED', ?)
            """,
            (
                refund_reference,
                order["id"],
                order["total_cents"],
                self.clock.iso(),
            ),
        )
        self.audit.record(
            connection,
            None,
            "LATE_PAYMENT_REFUNDED",
            f"order:{order['id']}",
            "SUCCESS",
        )
        return self._order_dict(connection, order["id"])

    def _close_order(self, connection: Any, order_id: int) -> None:
        order = self._get_order(connection, order_id)
        if order["status"] != OrderStatus.PENDING_PAYMENT.value:
            return
        tickets = connection.execute(
            "SELECT ticket_type_id FROM tickets WHERE order_id = ?", (order_id,)
        ).fetchall()
        for ticket in tickets:
            connection.execute(
                "UPDATE ticket_types SET remaining = remaining + 1 WHERE id = ?",
                (ticket["ticket_type_id"],),
            )
        connection.execute(
            "UPDATE tickets SET status = ? WHERE order_id = ?",
            (TicketStatus.CANCELLED.value, order_id),
        )
        connection.execute(
            "UPDATE orders SET status = ? WHERE id = ?",
            (OrderStatus.CANCELLED.value, order_id),
        )

    def _order_dict(self, connection: Any, order_id: int) -> dict[str, Any]:
        order = self._get_order(connection, order_id)
        tickets = connection.execute(
            """
            SELECT id, ticket_type_id, attendee_name, status, created_at
            FROM tickets WHERE order_id = ? ORDER BY id
            """,
            (order_id,),
        ).fetchall()
        return {
            **dict(order),
            "total_amount": f"{order['total_cents'] / 100:.2f}",
            "tickets": [dict(row) for row in tickets],
        }

    @staticmethod
    def _get_order(connection: Any, order_id: int) -> Any:
        order = connection.execute(
            "SELECT * FROM orders WHERE id = ?", (order_id,)
        ).fetchone()
        if order is None:
            raise NotFoundError("订单不存在")
        return order

    @staticmethod
    def _assert_order_owner(order: Any, user_id: int) -> None:
        if order["user_id"] != user_id:
            raise AuthorizationError("无权操作此订单")

    @classmethod
    def _validate_attendees(cls, attendees: list[dict[str, str]]) -> None:
        if not isinstance(attendees, list) or not attendees:
            raise ValidationError("至少需要填写一位观演人")
        if len(attendees) > cls.MAX_TICKETS_PER_ORDER:
            raise ValidationError("一个账号一次最多购买三张票")
        for attendee in attendees:
            if not isinstance(attendee, dict):
                raise ValidationError("观演人信息格式无效")
            if not isinstance(attendee.get("name"), str) or not attendee["name"].strip():
                raise ValidationError("观演人姓名不能为空")
            validate_id_card(attendee.get("id_card"))
