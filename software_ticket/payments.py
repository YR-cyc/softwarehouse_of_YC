"""可替换的支付渠道抽象和本地模拟实现。"""

import secrets
from typing import Protocol

from .errors import PaymentError


class PaymentGateway(Protocol):
    def charge(self, order_id: int, amount_cents: int) -> str:
        """扣款成功时返回渠道交易号。"""

    def refund(self, order_id: int, amount_cents: int) -> str:
        """退款成功时返回渠道退款号。"""


class MockPaymentGateway:
    """教学用渠道模拟器，不会连接真实支付平台或处理真实资金。"""

    def __init__(self):
        self.fail_next_charge = False
        self.fail_next_refund = False

    def charge(self, order_id: int, amount_cents: int) -> str:
        if self.fail_next_charge:
            self.fail_next_charge = False
            raise PaymentError("模拟支付渠道返回失败")
        return f"mock-pay-{order_id}-{secrets.token_hex(8)}"

    def refund(self, order_id: int, amount_cents: int) -> str:
        if self.fail_next_refund:
            self.fail_next_refund = False
            raise PaymentError("模拟支付渠道退款失败")
        return f"mock-refund-{order_id}-{secrets.token_hex(8)}"
