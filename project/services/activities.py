"""活动发布、审核、浏览和组织者取消服务。"""

from datetime import timedelta
from typing import Any

from ..audit import AuditService
from ..clock import Clock
from ..database import Database
from ..enums import (
    ActivityStatus,
    OrderStatus,
    ReviewResult,
    StaffRole,
    TicketStatus,
    WaitlistStatus,
)
from ..errors import AuthorizationError, ConflictError, NotFoundError, ValidationError
from ..notifications import NotificationService
from ..payments import PaymentGateway
from ..services.users import UserService
from ..validation import (
    money_to_cents,
    optional_text,
    parse_datetime,
    positive_integer,
    required_text,
)


class ActivityService:
    """协调活动生命周期，并让审核、取消等操作具备审计记录。"""

    REQUIRED_FIELDS = (
        "title",
        "intro",
        "description",
        "start_time",
        "end_time",
        "sale_start_time",
        "location",
        "total_quota",
        "ticket_types",
    )

    def __init__(
        self,
        database: Database,
        clock: Clock,
        users: UserService,
        audit: AuditService,
        notifications: NotificationService,
        payments: PaymentGateway,
    ):
        self.database = database
        self.clock = clock
        self.users = users
        self.audit = audit
        self.notifications = notifications
        self.payments = payments

    def create_draft(self, organizer_id: int, data: dict[str, Any]) -> dict[str, Any]:
        with self.database.transaction() as connection:
            organizer = self.users.get_by_id(connection, organizer_id)
            self._assert_not_penalized(organizer)
            prepared = self._validate_activity(data)
            self._assert_quota_limit(organizer, prepared["total_quota"])
            cursor = connection.execute(
                """
                INSERT INTO activities
                    (organizer_id, title, intro, description, start_time, end_time,
                     sale_start_time, location, total_quota, refund_policy, status,
                     created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    organizer_id,
                    prepared["title"],
                    prepared["intro"],
                    prepared["description"],
                    prepared["start_time"],
                    prepared["end_time"],
                    prepared["sale_start_time"],
                    prepared["location"],
                    prepared["total_quota"],
                    prepared["refund_policy"],
                    ActivityStatus.DRAFT.value,
                    self.clock.iso(),
                ),
            )
            activity_id = int(cursor.lastrowid)
            for ticket in prepared["ticket_types"]:
                connection.execute(
                    """
                    INSERT INTO ticket_types
                        (activity_id, name, price_cents, quota, remaining, waitlist_stock)
                    VALUES (?, ?, ?, ?, ?, 0)
                    """,
                    (
                        activity_id,
                        ticket["name"],
                        ticket["price_cents"],
                        ticket["quota"],
                        ticket["quota"],
                    ),
                )
            self.audit.record(
                connection, organizer_id, "ACTIVITY_CREATED",
                f"activity:{activity_id}", "SUCCESS",
            )
            return self._activity_dict(connection, activity_id)

    def submit_for_review(self, organizer_id: int, activity_id: int) -> dict[str, Any]:
        with self.database.transaction() as connection:
            activity = self._get_activity(connection, activity_id)
            self._assert_owner(activity, organizer_id)
            organizer = self.users.get_by_id(connection, organizer_id)
            self._assert_not_penalized(organizer)
            self._assert_quota_limit(organizer, activity["total_quota"])
            if activity["status"] not in (
                ActivityStatus.DRAFT.value,
                ActivityStatus.REJECTED.value,
            ):
                raise ConflictError("当前活动状态不能提交审核")
            self._validate_existing_activity(connection, activity_id)
            connection.execute(
                "UPDATE activities SET status = ? WHERE id = ?",
                (ActivityStatus.PENDING_REVIEW.value, activity_id),
            )
            self.audit.record(
                connection, organizer_id, "ACTIVITY_SUBMITTED",
                f"activity:{activity_id}", "SUCCESS",
            )
            return self._activity_dict(connection, activity_id)

    def review(
        self,
        reviewer_id: int,
        activity_id: int,
        result: str,
        comment: str = "",
    ) -> dict[str, Any]:
        try:
            decision = ReviewResult(result)
        except ValueError as exc:
            raise ValidationError("审核结果必须是 APPROVED 或 REJECTED") from exc
        note = optional_text(comment, "审核意见", 1000)
        with self.database.transaction() as connection:
            if not self.users.has_role(connection, reviewer_id, StaffRole.ADMIN):
                raise AuthorizationError("只有平台管理员可以审核活动")
            activity = self._get_activity(connection, activity_id)
            if activity["status"] != ActivityStatus.PENDING_REVIEW.value:
                raise ConflictError("活动当前不处于待审核状态")
            status = (
                ActivityStatus.PUBLISHED.value
                if decision is ReviewResult.APPROVED
                else ActivityStatus.REJECTED.value
            )
            connection.execute(
                "UPDATE activities SET status = ? WHERE id = ?", (status, activity_id)
            )
            connection.execute(
                """
                INSERT INTO review_records
                    (activity_id, reviewer_id, result, comment, reviewed_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (activity_id, reviewer_id, decision.value, note, self.clock.iso()),
            )
            self.notifications.enqueue(
                connection,
                activity["organizer_id"],
                "活动审核结果",
                f"活动“{activity['title']}”审核结果：{decision.value}。{note}",
            )
            self.audit.record(
                connection, reviewer_id, "ACTIVITY_REVIEWED",
                f"activity:{activity_id}", decision.value, note,
            )
            return self._activity_dict(connection, activity_id)

    def browse(
        self,
        keyword: str = "",
        status: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        args: list[Any] = []
        clauses = ["status IN (?, ?)"]
        args.extend([ActivityStatus.PUBLISHED.value, ActivityStatus.ON_SALE.value])
        if keyword.strip():
            clauses.append("(title LIKE ? OR intro LIKE ? OR location LIKE ?)")
            pattern = f"%{keyword.strip()}%"
            args.extend([pattern, pattern, pattern])
        if status:
            if status not in (ActivityStatus.PUBLISHED.value, ActivityStatus.ON_SALE.value):
                raise ValidationError("仅能按公开活动状态筛选")
            clauses.append("status = ?")
            args.append(status)
        args.append(min(max(limit, 1), 200))
        with self.database.transaction(write=False) as connection:
            rows = connection.execute(
                f"""
                SELECT id FROM activities WHERE {' AND '.join(clauses)}
                ORDER BY start_time LIMIT ?
                """,
                args,
            ).fetchall()
            return [self._activity_dict(connection, row["id"]) for row in rows]

    def get(self, activity_id: int) -> dict[str, Any]:
        with self.database.transaction(write=False) as connection:
            activity = self._get_activity(connection, activity_id)
            if activity["status"] not in (
                ActivityStatus.PUBLISHED.value,
                ActivityStatus.ON_SALE.value,
            ):
                raise NotFoundError("活动不存在或尚未公开")
            return self._activity_dict(connection, activity_id)

    def get_for_organizer(self, organizer_id: int, activity_id: int) -> dict[str, Any]:
        with self.database.transaction(write=False) as connection:
            activity = self._get_activity(connection, activity_id)
            self._assert_owner(activity, organizer_id)
            return self._activity_dict(connection, activity_id)

    def activate_due_sales(self) -> int:
        now = self.clock.iso()
        with self.database.transaction() as connection:
            cursor = connection.execute(
                """
                UPDATE activities SET status = ?
                WHERE status = ? AND sale_start_time <= ?
                """,
                (ActivityStatus.ON_SALE.value, ActivityStatus.PUBLISHED.value, now),
            )
            return cursor.rowcount

    def cancel(
        self,
        organizer_id: int,
        activity_id: int,
        reason: str,
        force: bool = False,
    ) -> dict[str, Any]:
        explanation = required_text(reason, "取消原因", 1000)
        with self.database.transaction() as connection:
            activity = self._get_activity(connection, activity_id)
            self._assert_owner(activity, organizer_id)
            if activity["status"] not in (
                ActivityStatus.PUBLISHED.value,
                ActivityStatus.ON_SALE.value,
            ):
                raise ConflictError("当前活动状态不能取消")
            organizer = self.users.get_by_id(connection, organizer_id)
            self._assert_not_penalized(organizer)
            start_time = parse_datetime(activity["start_time"], "活动开始时间")
            days_to_start = (start_time - self.clock.now()).total_seconds() / 86400
            paid_attendees = connection.execute(
                """
                SELECT COUNT(*) AS count FROM tickets
                WHERE activity_id = ? AND status IN (?, ?, ?)
                """,
                (
                    activity_id,
                    TicketStatus.VALID.value,
                    TicketStatus.VERIFIED.value,
                    TicketStatus.REFUNDING.value,
                ),
            ).fetchone()["count"]
            eligible = 0 <= days_to_start <= 5 and paid_attendees < activity["total_quota"] / 2
            if not eligible and not force:
                raise ConflictError("不符合活动开始前5天且报名人数低于半额的取消条件")
            penalty = not eligible
            connection.execute(
                """
                UPDATE activities
                SET status = ?, cancellation_reason = ?, cancellation_penalty = ?
                WHERE id = ?
                """,
                (ActivityStatus.CANCELLED.value, explanation, int(penalty), activity_id),
            )
            orders = connection.execute(
                """
                SELECT DISTINCT o.id, o.user_id, o.total_cents
                FROM orders o JOIN tickets t ON t.order_id = o.id
                WHERE o.activity_id = ? AND o.status = ?
                """,
                (activity_id, OrderStatus.PAID.value),
            ).fetchall()
            for order in orders:
                self._refund_cancelled_order(connection, order)
            waiting_entries = connection.execute(
                """
                SELECT id, user_id, prepaid_cents FROM waitlist_entries
                WHERE activity_id = ? AND status = ?
                """,
                (activity_id, WaitlistStatus.WAITING.value),
            ).fetchall()
            for entry in waiting_entries:
                self._refund_cancelled_waitlist_entry(connection, entry)
            if penalty:
                penalty_until = (self.clock.now() + timedelta(days=30)).isoformat()
                connection.execute(
                    """
                    UPDATE users
                    SET penalty_until = ?, quota_limit = MAX(1, quota_limit / 2)
                    WHERE id = ?
                    """,
                    (penalty_until, organizer_id),
                )
            self.audit.record(
                connection, organizer_id, "ACTIVITY_CANCELLED",
                f"activity:{activity_id}", "PENALIZED" if penalty else "SUCCESS",
                explanation,
            )
            return self._activity_dict(connection, activity_id)

    def finish_due_activities(self) -> int:
        now = self.clock.iso()
        with self.database.transaction() as connection:
            rows = connection.execute(
                """
                SELECT id FROM activities
                WHERE status IN (?, ?) AND end_time <= ?
                """,
                (ActivityStatus.PUBLISHED.value, ActivityStatus.ON_SALE.value, now),
            ).fetchall()
            for row in rows:
                connection.execute(
                    "UPDATE activities SET status = ? WHERE id = ?",
                    (ActivityStatus.FINISHED.value, row["id"]),
                )
                self.audit.record(
                    connection, None, "ACTIVITY_FINISHED",
                    f"activity:{row['id']}", "SUCCESS",
                )
            return len(rows)

    def _refund_cancelled_order(self, connection: Any, order: Any) -> None:
        reference = self.payments.refund(order["id"], order["total_cents"])
        connection.execute(
            """
            INSERT OR IGNORE INTO payment_transactions
                (reference, order_id, kind, amount_cents, status, created_at)
            VALUES (?, ?, 'REFUND', ?, 'SUCCEEDED', ?)
            """,
            (reference, order["id"], order["total_cents"], self.clock.iso()),
        )
        connection.execute(
            "UPDATE orders SET status = ? WHERE id = ?",
            (OrderStatus.REFUNDED.value, order["id"]),
        )
        tickets = connection.execute(
            """
            SELECT t.id, t.ticket_type_id, tt.price_cents
            FROM tickets t
            JOIN ticket_types tt ON tt.id = t.ticket_type_id
            WHERE t.order_id = ? AND t.status = ?
            """,
            (order["id"], TicketStatus.VALID.value),
        ).fetchall()
        for ticket in tickets:
            connection.execute(
                "UPDATE tickets SET status = ? WHERE id = ?",
                (TicketStatus.REFUNDED.value, ticket["id"]),
            )
            connection.execute(
                "UPDATE ticket_types SET waitlist_stock = waitlist_stock + 1 WHERE id = ?",
                (ticket["ticket_type_id"],),
            )
            connection.execute(
                """
                INSERT INTO refund_records
                    (order_id, ticket_id, user_id, apply_time, deduct_rate,
                     refund_cents, status, reason)
                VALUES (?, ?, ?, ?, 0, ?, 'DONE', '活动取消原路退款')
                """,
                (
                    order["id"], ticket["id"], order["user_id"], self.clock.iso(),
                    ticket["price_cents"],
                ),
            )
        self.notifications.enqueue(
            connection, order["user_id"], "活动取消退款",
            f"活动已取消，订单 {order['id']} 将原路退款。",
        )

    def _refund_cancelled_waitlist_entry(
        self,
        connection: Any,
        entry: Any,
    ) -> None:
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
            (
                reference,
                entry["id"],
                entry["prepaid_cents"],
                self.clock.iso(),
            ),
        )
        self.notifications.enqueue(
            connection,
            entry["user_id"],
            "活动取消候补退款",
            f"活动已取消，候补申请 {entry['id']} 的预付款已原路退回。",
        )

    def _validate_activity(self, data: dict[str, Any]) -> dict[str, Any]:
        missing = [field for field in self.REQUIRED_FIELDS if field not in data]
        if missing:
            raise ValidationError(f"缺少必填字段：{', '.join(missing)}")
        start = parse_datetime(data["start_time"], "活动开始时间")
        end = parse_datetime(data["end_time"], "活动结束时间")
        sale = parse_datetime(data["sale_start_time"], "开票时间")
        if end <= start:
            raise ValidationError("活动结束时间必须晚于开始时间")
        if sale >= start:
            raise ValidationError("开票时间必须早于活动开始时间")
        quota = positive_integer(data["total_quota"], "活动总名额")
        raw_types = data["ticket_types"]
        if not isinstance(raw_types, list) or not raw_types:
            raise ValidationError("至少需要配置一个票种")
        prepared_types: list[dict[str, Any]] = []
        names: set[str] = set()
        total_ticket_quota = 0
        for raw in raw_types:
            if not isinstance(raw, dict):
                raise ValidationError("票种必须是对象")
            name = required_text(raw.get("name"), "票种名称", 100)
            if name in names:
                raise ValidationError("票种名称不能重复")
            names.add(name)
            ticket_quota = positive_integer(raw.get("quota"), "票种名额")
            total_ticket_quota += ticket_quota
            prepared_types.append(
                {
                    "name": name,
                    "price_cents": money_to_cents(raw.get("price"), "票价"),
                    "quota": ticket_quota,
                }
            )
        if total_ticket_quota != quota:
            raise ValidationError("各票种名额之和必须等于活动总名额")
        return {
            "title": required_text(data["title"], "活动名称", 200),
            "intro": required_text(data["intro"], "活动简介", 1000),
            "description": required_text(data["description"], "活动详细介绍", 10000),
            "start_time": start.isoformat(),
            "end_time": end.isoformat(),
            "sale_start_time": sale.isoformat(),
            "location": required_text(data["location"], "活动地点", 500),
            "total_quota": quota,
            "refund_policy": optional_text(data.get("refund_policy"), "退改规则", 1000),
            "ticket_types": prepared_types,
        }

    def _validate_existing_activity(self, connection: Any, activity_id: int) -> None:
        activity = self._get_activity(connection, activity_id)
        for field in ("title", "intro", "description", "location"):
            if not activity[field].strip():
                raise ValidationError(f"{field}不能为空")
        count = connection.execute(
            "SELECT COUNT(*) AS count FROM ticket_types WHERE activity_id = ?",
            (activity_id,),
        ).fetchone()["count"]
        if count == 0:
            raise ValidationError("至少需要配置一个票种")

    def _activity_dict(self, connection: Any, activity_id: int) -> dict[str, Any]:
        activity = self._get_activity(connection, activity_id)
        tickets = connection.execute(
            """
            SELECT id, name, price_cents, quota, remaining, waitlist_stock
            FROM ticket_types WHERE activity_id = ? ORDER BY id
            """,
            (activity_id,),
        ).fetchall()
        reviews = connection.execute(
            """
            SELECT result, comment, reviewed_at FROM review_records
            WHERE activity_id = ? ORDER BY id DESC
            """,
            (activity_id,),
        ).fetchall()
        result = dict(activity)
        result["ticket_types"] = [
            {
                **dict(row),
                "price": f"{row['price_cents'] / 100:.2f}",
            }
            for row in tickets
        ]
        result["reviews"] = [dict(row) for row in reviews]
        return result

    @staticmethod
    def _get_activity(connection: Any, activity_id: int) -> Any:
        activity = connection.execute(
            "SELECT * FROM activities WHERE id = ?", (activity_id,)
        ).fetchone()
        if activity is None:
            raise NotFoundError("活动不存在")
        return activity

    @staticmethod
    def _assert_owner(activity: Any, organizer_id: int) -> None:
        if activity["organizer_id"] != organizer_id:
            raise AuthorizationError("只有活动发起者可以执行此操作")

    def _assert_not_penalized(self, organizer: Any) -> None:
        penalty_until = organizer["penalty_until"]
        if penalty_until and self.clock.now() < parse_datetime(
            penalty_until, "惩罚截止时间"
        ):
            raise ConflictError("组织者处于活动发布限制期")

    @staticmethod
    def _assert_quota_limit(organizer: Any, total_quota: int) -> None:
        if total_quota > organizer["quota_limit"]:
            raise ConflictError("活动名额超过组织者当前限制")
