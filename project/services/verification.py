"""实名验票核销服务。"""

import sqlite3
from typing import Any

from ..audit import AuditService
from ..clock import Clock
from ..database import Database
from ..enums import ActivityStatus, StaffRole, TicketStatus
from ..errors import AuthorizationError, ConflictError, NotFoundError
from ..services.users import UserService
from ..validation import parse_datetime, validate_id_card


class VerificationService:
    def __init__(
        self,
        database: Database,
        clock: Clock,
        users: UserService,
        audit: AuditService,
    ):
        self.database = database
        self.clock = clock
        self.users = users
        self.audit = audit

    def verify(
        self,
        checker_id: int,
        ticket_id: int,
        attendee_id_card: str,
    ) -> dict[str, Any]:
        card = validate_id_card(attendee_id_card)
        try:
            with self.database.transaction() as connection:
                if not self.users.has_role(connection, checker_id, StaffRole.CHECKER):
                    raise AuthorizationError("需要核销人员权限")
                ticket = connection.execute(
                    "SELECT * FROM tickets WHERE id = ?", (ticket_id,)
                ).fetchone()
                if ticket is None:
                    raise NotFoundError("门票不存在")
                if ticket["attendee_id_card"] != card:
                    raise AuthorizationError("证件信息与门票实名信息不匹配")
                activity = connection.execute(
                    "SELECT * FROM activities WHERE id = ?", (ticket["activity_id"],)
                ).fetchone()
                if activity["status"] in (
                    ActivityStatus.CANCELLED.value,
                    ActivityStatus.FINISHED.value,
                ):
                    raise ConflictError("活动当前不能核销")
                if self.clock.now() >= parse_datetime(
                    activity["end_time"], "活动结束时间"
                ):
                    raise ConflictError("活动已结束，不能核销")
                if ticket["status"] != TicketStatus.VALID.value:
                    raise ConflictError("门票已核销、已退票或已失效")
                cursor = connection.execute(
                    """
                    UPDATE tickets SET status = ?
                    WHERE id = ? AND status = ?
                    """,
                    (TicketStatus.VERIFIED.value, ticket_id, TicketStatus.VALID.value),
                )
                if cursor.rowcount != 1:
                    raise ConflictError("门票状态已变化，请重新查询")
                verify_time = self.clock.iso()
                record = connection.execute(
                    """
                    INSERT INTO verification_records(ticket_id, verifier_id, verify_time)
                    VALUES (?, ?, ?)
                    """,
                    (ticket_id, checker_id, verify_time),
                )
                self.audit.record(
                    connection, checker_id, "TICKET_VERIFIED",
                    f"ticket:{ticket_id}", "SUCCESS",
                )
                return {
                    "verification_id": int(record.lastrowid),
                    "ticket_id": ticket_id,
                    "status": TicketStatus.VERIFIED.value,
                    "verify_time": verify_time,
                }
        except sqlite3.IntegrityError as exc:
            raise ConflictError("该门票已经被核销") from exc

    def history(self, checker_id: int, activity_id: int | None = None) -> list[dict[str, Any]]:
        with self.database.transaction(write=False) as connection:
            if not self.users.has_role(connection, checker_id, StaffRole.CHECKER):
                raise AuthorizationError("需要核销人员权限")
            query = """
                SELECT v.id, v.ticket_id, v.verifier_id, v.verify_time,
                       t.activity_id, t.attendee_name
                FROM verification_records v
                JOIN tickets t ON t.id = v.ticket_id
            """
            parameters: tuple[Any, ...] = ()
            if activity_id is not None:
                query += " WHERE t.activity_id = ?"
                parameters = (activity_id,)
            query += " ORDER BY v.id DESC LIMIT 500"
            return [dict(row) for row in connection.execute(query, parameters).fetchall()]
