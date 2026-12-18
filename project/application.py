"""应用组装与对外门面。"""

from pathlib import Path
from typing import Any

from .audit import AuditService
from .clock import Clock
from .database import Database
from .notifications import NotificationService
from .payments import MockPaymentGateway, PaymentGateway
from .security import TokenStore
from .services.activities import ActivityService
from .services.orders import OrderService
from .services.refunds import RefundService
from .services.risk import RiskControlService
from .services.users import UserService
from .services.verification import VerificationService
from .services.waitlist import WaitlistService


class Application:
    """构造并持有同一数据库和时钟的所有领域服务。"""

    def __init__(
        self,
        database_path: str | Path = "data/ticketing.sqlite3",
        clock: Clock | None = None,
        payments: PaymentGateway | None = None,
    ):
        self.clock = clock or Clock()
        self.database = Database(database_path)
        self.payments = payments or MockPaymentGateway()
        self.tokens = TokenStore()
        self.users = UserService(self.database, self.clock)
        self.audit = AuditService(self.database, self.clock)
        self.notifications = NotificationService(self.database, self.clock)
        self.risk = RiskControlService(
            self.database, self.clock, self.users, self.audit
        )
        self.activities = ActivityService(
            self.database,
            self.clock,
            self.users,
            self.audit,
            self.notifications,
            self.payments,
        )
        self.orders = OrderService(
            self.database,
            self.clock,
            self.users,
            self.risk,
            self.payments,
            self.audit,
        )
        self.waitlist = WaitlistService(
            self.database,
            self.clock,
            self.users,
            self.risk,
            self.payments,
            self.notifications,
            self.audit,
        )
        self.refunds = RefundService(
            self.database,
            self.clock,
            self.users,
            self.payments,
            self.notifications,
            self.audit,
        )
        self.verification = VerificationService(
            self.database,
            self.clock,
            self.users,
            self.audit,
        )

    def maintenance(self) -> dict[str, int]:
        """执行到期状态和过期订单维护。"""
        return {
            "closed_orders": self.orders.close_expired_orders(),
            "activated_sales": self.activities.activate_due_sales(),
            "finished_activities": self.activities.finish_due_activities(),
            "closed_waitlist": self.waitlist.close_due_losers(),
        }

    def register_and_login(
        self,
        username: str,
        password: str,
        real_name: str,
        id_card: str,
        phone: str,
    ) -> dict[str, Any]:
        user = self.users.register(
            username, password, real_name, id_card, phone
        )
        token = self.tokens.issue(user["id"])
        return {"token": token, "user": user}
