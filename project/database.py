"""SQLite 数据库连接、事务和表结构。"""

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Generator


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    real_name TEXT NOT NULL,
    id_card TEXT NOT NULL UNIQUE,
    phone TEXT NOT NULL,
    verified INTEGER NOT NULL DEFAULT 1,
    risk_status TEXT NOT NULL DEFAULT 'NORMAL',
    penalty_until TEXT,
    quota_limit INTEGER NOT NULL DEFAULT 100,
    refund_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS staff_roles (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    PRIMARY KEY (user_id, role)
);
CREATE TABLE IF NOT EXISTS activities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    organizer_id INTEGER NOT NULL REFERENCES users(id),
    title TEXT NOT NULL,
    intro TEXT NOT NULL,
    description TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    sale_start_time TEXT NOT NULL,
    location TEXT NOT NULL,
    total_quota INTEGER NOT NULL,
    refund_policy TEXT NOT NULL,
    status TEXT NOT NULL,
    cancellation_reason TEXT,
    cancellation_penalty INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ticket_types (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    activity_id INTEGER NOT NULL REFERENCES activities(id),
    name TEXT NOT NULL,
    price_cents INTEGER NOT NULL CHECK (price_cents >= 0),
    quota INTEGER NOT NULL CHECK (quota > 0),
    remaining INTEGER NOT NULL CHECK (remaining >= 0),
    waitlist_stock INTEGER NOT NULL DEFAULT 0 CHECK (waitlist_stock >= 0),
    UNIQUE (activity_id, name)
);
CREATE TABLE IF NOT EXISTS review_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    activity_id INTEGER NOT NULL REFERENCES activities(id),
    reviewer_id INTEGER NOT NULL REFERENCES users(id),
    result TEXT NOT NULL,
    comment TEXT NOT NULL,
    reviewed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    activity_id INTEGER NOT NULL REFERENCES activities(id),
    status TEXT NOT NULL,
    total_cents INTEGER NOT NULL CHECK (total_cents >= 0),
    payment_reference TEXT,
    created_at TEXT NOT NULL,
    paid_at TEXT,
    source TEXT NOT NULL DEFAULT 'PURCHASE'
);
CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    activity_id INTEGER NOT NULL REFERENCES activities(id),
    ticket_type_id INTEGER NOT NULL REFERENCES ticket_types(id),
    attendee_name TEXT NOT NULL,
    attendee_id_card TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_active_activity_attendee
ON tickets(activity_id, attendee_id_card)
WHERE status IN ('VALID', 'VERIFIED', 'REFUNDING');
CREATE INDEX IF NOT EXISTS ix_orders_user_created ON orders(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_tickets_order ON tickets(order_id);
CREATE TABLE IF NOT EXISTS refund_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    ticket_id INTEGER REFERENCES tickets(id),
    user_id INTEGER NOT NULL REFERENCES users(id),
    apply_time TEXT NOT NULL,
    deduct_rate REAL NOT NULL,
    refund_cents INTEGER NOT NULL,
    status TEXT NOT NULL,
    reason TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS verification_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id INTEGER NOT NULL UNIQUE REFERENCES tickets(id),
    verifier_id INTEGER NOT NULL REFERENCES users(id),
    verify_time TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS waitlist_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    activity_id INTEGER NOT NULL REFERENCES activities(id),
    ticket_type_id INTEGER NOT NULL REFERENCES ticket_types(id),
    user_id INTEGER NOT NULL REFERENCES users(id),
    attendee_name TEXT NOT NULL,
    attendee_id_card TEXT NOT NULL,
    prepaid_cents INTEGER NOT NULL,
    status TEXT NOT NULL,
    join_time TEXT NOT NULL,
    order_id INTEGER REFERENCES orders(id),
    payment_reference TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_active_waitlist_attendee
ON waitlist_entries(activity_id, attendee_id_card)
WHERE status = 'WAITING';
CREATE INDEX IF NOT EXISTS ix_waitlist_draw
ON waitlist_entries(activity_id, ticket_type_id, status, join_time);
CREATE TABLE IF NOT EXISTS risk_appeals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    reason TEXT NOT NULL,
    status TEXT NOT NULL,
    staff_id INTEGER REFERENCES users(id),
    resolution TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    resolved_at TEXT
);
CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    operator_id INTEGER REFERENCES users(id),
    operation TEXT NOT NULL,
    target TEXT NOT NULL,
    result TEXT NOT NULL,
    detail TEXT NOT NULL,
    occurred_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    channel TEXT NOT NULL,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'QUEUED',
    created_at TEXT NOT NULL,
    delivered_at TEXT
);
CREATE TABLE IF NOT EXISTS payment_transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    reference TEXT NOT NULL UNIQUE,
    order_id INTEGER REFERENCES orders(id),
    waitlist_entry_id INTEGER REFERENCES waitlist_entries(id),
    kind TEXT NOT NULL,
    amount_cents INTEGER NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS idempotency_keys (
    key TEXT PRIMARY KEY,
    operation TEXT NOT NULL,
    response_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


class Database:
    """每个事务独立连接，写事务采用 SQLite 保留锁避免库存超卖。"""

    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self.path,
            timeout=15,
            isolation_level=None,
            check_same_thread=False,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 15000")
        return connection

    def initialize(self) -> None:
        with self.connect() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(SCHEMA)

    @contextmanager
    def transaction(
        self, write: bool = True
    ) -> Generator[sqlite3.Connection, None, None]:
        connection = self.connect()
        try:
            connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def close(self) -> None:
        """预留统一生命周期入口；SQLite 连接按事务关闭。"""
        if self.path == ":memory:":
            return
        connection = self.connect()
        try:
            connection.execute("PRAGMA wal_checkpoint(PASSIVE)")
        except sqlite3.OperationalError:
            pass
        finally:
            connection.close()
