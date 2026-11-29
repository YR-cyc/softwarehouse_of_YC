"""用户注册、实名认证登录和平台角色服务。"""

import sqlite3
from typing import Any

from ..clock import Clock
from ..database import Database
from ..enums import StaffRole, UserRiskStatus
from ..errors import AuthenticationError, ConflictError, NotFoundError, ValidationError
from ..security import PasswordHasher
from ..validation import required_text, validate_id_card, validate_phone


class UserService:
    def __init__(self, database: Database, clock: Clock):
        self.database = database
        self.clock = clock

    def register(
        self,
        username: str,
        password: str,
        real_name: str,
        id_card: str,
        phone: str,
    ) -> dict[str, Any]:
        account = required_text(username, "用户名", 50)
        if len(account) < 3:
            raise ValidationError("用户名至少需要3个字符")
        if not isinstance(password, str) or len(password) < 8:
            raise ValidationError("密码至少需要8个字符")
        name = required_text(real_name, "真实姓名", 100)
        card = validate_id_card(id_card)
        contact = validate_phone(phone)
        try:
            with self.database.transaction() as connection:
                cursor = connection.execute(
                    """
                    INSERT INTO users
                        (username, password_hash, real_name, id_card, phone,
                         verified, risk_status, created_at)
                    VALUES (?, ?, ?, ?, ?, 1, ?, ?)
                    """,
                    (
                        account,
                        PasswordHasher.hash(password),
                        name,
                        card,
                        contact,
                        UserRiskStatus.NORMAL.value,
                        self.clock.iso(),
                    ),
                )
                user_id = int(cursor.lastrowid)
                return self._public_user(
                    connection.execute(
                        "SELECT * FROM users WHERE id = ?", (user_id,)
                    ).fetchone()
                )
        except sqlite3.IntegrityError as exc:
            raise ConflictError("用户名或身份证号已注册") from exc

    def login(self, username: str, password: str) -> dict[str, Any]:
        account = required_text(username, "用户名", 50)
        with self.database.transaction(write=False) as connection:
            user = connection.execute(
                "SELECT * FROM users WHERE username = ?", (account,)
            ).fetchone()
        if not user or not PasswordHasher.verify(password, user["password_hash"]):
            raise AuthenticationError("用户名或密码错误")
        return self._public_user(user)

    def get_user(self, user_id: int) -> dict[str, Any]:
        with self.database.transaction(write=False) as connection:
            user = connection.execute(
                "SELECT * FROM users WHERE id = ?", (user_id,)
            ).fetchone()
            if user is None:
                raise NotFoundError("用户不存在")
            return self._public_user(user)

    def grant_role(self, user_id: int, role: str) -> None:
        try:
            parsed_role = StaffRole(role)
        except ValueError as exc:
            raise ValidationError("未知的员工角色") from exc
        with self.database.transaction() as connection:
            if connection.execute(
                "SELECT 1 FROM users WHERE id = ?", (user_id,)
            ).fetchone() is None:
                raise NotFoundError("用户不存在")
            connection.execute(
                "INSERT OR IGNORE INTO staff_roles(user_id, role) VALUES (?, ?)",
                (user_id, parsed_role.value),
            )

    def has_role(self, connection: Any, user_id: int, role: StaffRole) -> bool:
        row = connection.execute(
            "SELECT 1 FROM staff_roles WHERE user_id = ? AND role = ?",
            (user_id, role.value),
        ).fetchone()
        return row is not None

    def get_by_id(self, connection: Any, user_id: int) -> Any:
        user = connection.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if user is None:
            raise NotFoundError("用户不存在")
        return user

    @staticmethod
    def _public_user(user: Any) -> dict[str, Any]:
        return {
            "id": user["id"],
            "username": user["username"],
            "real_name": user["real_name"],
            "id_card_masked": UserService._mask_id_card(user["id_card"]),
            "phone_masked": UserService._mask_phone(user["phone"]),
            "verified": bool(user["verified"]),
            "risk_status": user["risk_status"],
            "penalty_until": user["penalty_until"],
            "quota_limit": user["quota_limit"],
            "refund_count": user["refund_count"],
        }

    @staticmethod
    def _mask_id_card(value: str) -> str:
        return f"{value[:4]}{'*' * 10}{value[-4:]}"

    @staticmethod
    def _mask_phone(value: str) -> str:
        if len(value) < 7:
            return "*" * len(value)
        return f"{value[:3]}{'*' * (len(value) - 7)}{value[-4:]}"
