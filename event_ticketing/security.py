"""本地演示所用密码处理及会话令牌。"""

import hashlib
import hmac
import secrets


class PasswordHasher:
    """使用 PBKDF2-HMAC-SHA256；生产部署应迁移到受管身份系统。"""

    ITERATIONS = 310_000

    @classmethod
    def hash(cls, password: str) -> str:
        salt = secrets.token_bytes(16)
        derived = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt, cls.ITERATIONS
        )
        return f"pbkdf2_sha256${cls.ITERATIONS}${salt.hex()}${derived.hex()}"

    @classmethod
    def verify(cls, password: str, encoded: str) -> bool:
        try:
            algorithm, iterations, salt_hex, digest_hex = encoded.split("$")
            if algorithm != "pbkdf2_sha256":
                return False
            candidate = hashlib.pbkdf2_hmac(
                "sha256",
                password.encode("utf-8"),
                bytes.fromhex(salt_hex),
                int(iterations),
            )
        except (ValueError, TypeError):
            return False
        return hmac.compare_digest(candidate.hex(), digest_hex)


class TokenStore:
    """进程内 bearer token 存储，仅适用于本地教学演示。"""

    def __init__(self):
        self._tokens: dict[str, int] = {}

    def issue(self, user_id: int) -> str:
        token = secrets.token_urlsafe(32)
        self._tokens[token] = user_id
        return token

    def resolve(self, token: str | None) -> int | None:
        if not token:
            return None
        return self._tokens.get(token)

    def revoke(self, token: str) -> None:
        self._tokens.pop(token, None)

    def clear(self) -> None:
        self._tokens.clear()
