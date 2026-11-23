"""关键操作审计服务。"""

from typing import Any

from .clock import Clock
from .database import Database


class AuditService:
    def __init__(self, database: Database, clock: Clock):
        self.database = database
        self.clock = clock

    def record(
        self,
        connection: Any,
        operator_id: int | None,
        operation: str,
        target: str,
        result: str,
        detail: str = "",
    ) -> int:
        cursor = connection.execute(
            """
            INSERT INTO audit_logs
                (operator_id, operation, target, result, detail, occurred_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (operator_id, operation, target, result, detail, self.clock.iso()),
        )
        return int(cursor.lastrowid)

    def list_logs(
        self,
        operator_id: int | None = None,
        operation: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        parameters: list[Any] = []
        if operator_id is not None:
            clauses.append("operator_id = ?")
            parameters.append(operator_id)
        if operation:
            clauses.append("operation = ?")
            parameters.append(operation)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        parameters.append(min(max(limit, 1), 500))
        with self.database.transaction(write=False) as connection:
            rows = connection.execute(
                f"""
                SELECT id, operator_id, operation, target, result, detail, occurred_at
                FROM audit_logs {where}
                ORDER BY id DESC LIMIT ?
                """,
                parameters,
            ).fetchall()
            return [dict(row) for row in rows]
