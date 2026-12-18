"""领域状态枚举。"""

from enum import StrEnum


class UserRiskStatus(StrEnum):
    NORMAL = "NORMAL"
    BLOCKED = "BLOCKED"


class StaffRole(StrEnum):
    ADMIN = "ADMIN"
    CHECKER = "CHECKER"
    CUSTOMER_SERVICE = "CUSTOMER_SERVICE"


class ActivityStatus(StrEnum):
    DRAFT = "DRAFT"
    PENDING_REVIEW = "PENDING_REVIEW"
    REJECTED = "REJECTED"
    PUBLISHED = "PUBLISHED"
    ON_SALE = "ON_SALE"
    CANCELLED = "CANCELLED"
    FINISHED = "FINISHED"


class ReviewResult(StrEnum):
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class OrderStatus(StrEnum):
    PENDING_PAYMENT = "PENDING_PAYMENT"
    PAID = "PAID"
    CANCELLED = "CANCELLED"
    REFUNDED = "REFUNDED"


class TicketStatus(StrEnum):
    VALID = "VALID"
    VERIFIED = "VERIFIED"
    REFUNDING = "REFUNDING"
    REFUNDED = "REFUNDED"
    CANCELLED = "CANCELLED"


class WaitlistStatus(StrEnum):
    WAITING = "WAITING"
    WIN = "WIN"
    LOSE = "LOSE"
    REFUNDED = "REFUNDED"
    WITHDRAWN = "WITHDRAWN"


class AppealStatus(StrEnum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class RefundStatus(StrEnum):
    PROCESSING = "PROCESSING"
    DONE = "DONE"
    FAILED = "FAILED"
