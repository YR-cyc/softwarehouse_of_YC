"""购票事前风控、申诉和客服恢复服务。"""

from typing import Any

from ..audit import AuditService
from ..clock import Clock
from ..database import Database
from ..enums import AppealStatus, StaffRole, UserRiskStatus
from ..errors import AuthorizationError, ConflictError, NotFoundError
from ..services.users import UserService
from ..validation import required_text


class RiskControlService:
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

    def precheck(self, connection: Any, user_id: int) -> None:
        user = self.users.get_by_id(connection, user_id)
        if user["risk_status"] == UserRiskStatus.BLOCKED.value:
            raise ConflictError("购票资格已被风控拦截，可提交申诉")
        if user["refund_count"] >= 20:
            raise ConflictError("近期退票次数异常，购票请求已被拦截")

    def block(self, staff_id: int, user_id: int, reason: str) -> None:
        note = required_text(reason, "拦截原因", 1000)
        with self.database.transaction() as connection:
            self._require_role(connection, staff_id, StaffRole.CUSTOMER_SERVICE)
            self.users.get_by_id(connection, user_id)
            connection.execute(
                "UPDATE users SET risk_status = ? WHERE id = ?",
                (UserRiskStatus.BLOCKED.value, user_id),
            )
            self.audit.record(
                connection, staff_id, "RISK_BLOCKED", f"user:{user_id}", "SUCCESS", note
            )

    def submit_appeal(self, user_id: int, reason: str) -> dict[str, Any]:
        note = required_text(reason, "申诉理由", 2000)
        with self.database.transaction() as connection:
            user = self.users.get_by_id(connection, user_id)
            if (
                user["risk_status"] != UserRiskStatus.BLOCKED.value
                and user["refund_count"] < 20
            ):
                raise ConflictError("当前账号未被风控拦截，无需申诉")
            existing = connection.execute(
                """
                SELECT id FROM risk_appeals
                WHERE user_id = ? AND status = ?
                """,
                (user_id, AppealStatus.PENDING.value),
            ).fetchone()
            if existing:
                raise ConflictError("已有待处理申诉")
            cursor = connection.execute(
                """
                INSERT INTO risk_appeals(user_id, reason, status, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (user_id, note, AppealStatus.PENDING.value, self.clock.iso()),
            )
            appeal_id = int(cursor.lastrowid)
            self.audit.record(
                connection, user_id, "RISK_APPEAL_SUBMITTED",
                f"appeal:{appeal_id}", "SUCCESS",
            )
            return self._get_appeal(connection, appeal_id)

    def resolve_appeal(
        self,
        staff_id: int,
        appeal_id: int,
        approve: bool,
        resolution: str,
    ) -> dict[str, Any]:
        note = required_text(resolution, "处理意见", 1000)
        with self.database.transaction() as connection:
            self._require_role(connection, staff_id, StaffRole.CUSTOMER_SERVICE)
            appeal = self._get_appeal(connection, appeal_id)
            if appeal["status"] != AppealStatus.PENDING.value:
                raise ConflictError("申诉已经处理")
            status = AppealStatus.APPROVED if approve else AppealStatus.REJECTED
            connection.execute(
                """
                UPDATE risk_appeals
                SET status = ?, staff_id = ?, resolution = ?, resolved_at = ?
                WHERE id = ?
                """,
                (status.value, staff_id, note, self.clock.iso(), appeal_id),
            )
            if approve:
                connection.execute(
                    """
                    UPDATE users
                    SET risk_status = ?, refund_count = 0
                    WHERE id = ?
                    """,
                    (UserRiskStatus.NORMAL.value, appeal["user_id"]),
                )
            self.audit.record(
                connection, staff_id, "RISK_APPEAL_RESOLVED",
                f"appeal:{appeal_id}", status.value, note,
            )
            return self._get_appeal(connection, appeal_id)

    def get_appeal(self, requester_id: int, appeal_id: int) -> dict[str, Any]:
        with self.database.transaction(write=False) as connection:
            appeal = self._get_appeal(connection, appeal_id)
            if appeal["user_id"] != requester_id:
                self._require_role(connection, requester_id, StaffRole.CUSTOMER_SERVICE)
            return appeal

    def _get_appeal(self, connection: Any, appeal_id: int) -> dict[str, Any]:
        row = connection.execute(
            "SELECT * FROM risk_appeals WHERE id = ?", (appeal_id,)
        ).fetchone()
        if row is None:
            raise NotFoundError("申诉记录不存在")
        return dict(row)

    def _require_role(self, connection: Any, user_id: int, role: StaffRole) -> None:
        if not self.users.has_role(connection, user_id, role):
            raise AuthorizationError(f"需要 {role.value} 员工权限")
