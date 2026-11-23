"""通知适配器和站内通知发件箱。"""

from typing import Any

from .clock import Clock
from .database import Database


class NotificationService:
    """将通知写入发件箱；外部短信/站内信渠道可替换此适配器。"""

    def __init__(self, database: Database, clock: Clock):
        self.database = database
        self.clock = clock

    def enqueue(
        self,
        connection: Any,
        user_id: int,
        subject: str,
        body: str,
        channel: str = "IN_APP",
    ) -> int:
        cursor = connection.execute(
            """
            INSERT INTO notifications
                (user_id, channel, subject, body, status, created_at)
            VALUES (?, ?, ?, ?, 'QUEUED', ?)
            """,
            (user_id, channel, subject, body, self.clock.iso()),
        )
        return int(cursor.lastrowid)

    def list_for_user(self, user_id: int, limit: int = 100) -> list[dict[str, Any]]:
        with self.database.transaction(write=False) as connection:
            rows = connection.execute(
                """
                SELECT id, channel, subject, body, status, created_at, delivered_at
                FROM notifications WHERE user_id = ?
                ORDER BY id DESC LIMIT ?
                """,
                (user_id, min(max(limit, 1), 500)),
            ).fetchall()
            return [dict(row) for row in rows]

    def mark_delivered(self, notification_id: int) -> bool:
        with self.database.transaction() as connection:
            cursor = connection.execute(
                """
                UPDATE notifications SET status = 'DELIVERED', delivered_at = ?
                WHERE id = ? AND status = 'QUEUED'
                """,
                (self.clock.iso(), notification_id),
            )
            return cursor.rowcount == 1
