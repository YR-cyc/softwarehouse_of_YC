"""边界输入验证和标准化。"""

import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

from .errors import ValidationError


_ID_CARD_PATTERN = re.compile(r"^[0-9]{17}[0-9Xx]$")
_PHONE_PATTERN = re.compile(r"^[0-9+() -]{6,24}$")


def required_text(value: Any, field: str, maximum: int = 5000) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"{field}必须是文本")
    result = value.strip()
    if not result:
        raise ValidationError(f"{field}不能为空")
    if len(result) > maximum:
        raise ValidationError(f"{field}长度不能超过{maximum}")
    return result


def optional_text(value: Any, field: str, maximum: int = 5000) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValidationError(f"{field}必须是文本")
    result = value.strip()
    if len(result) > maximum:
        raise ValidationError(f"{field}长度不能超过{maximum}")
    return result


def positive_integer(value: Any, field: str, allow_zero: bool = False) -> int:
    if isinstance(value, bool):
        raise ValidationError(f"{field}必须是整数")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"{field}必须是整数") from exc
    if str(value).strip() != str(parsed):
        raise ValidationError(f"{field}必须是整数")
    if parsed < (0 if allow_zero else 1):
        qualifier = "大于或等于0" if allow_zero else "大于0"
        raise ValidationError(f"{field}必须{qualifier}")
    return parsed


def money_to_cents(value: Any, field: str = "金额") -> int:
    try:
        amount = Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError) as exc:
        raise ValidationError(f"{field}格式无效") from exc
    if not amount.is_finite() or amount < 0:
        raise ValidationError(f"{field}必须是非负金额")
    return int(amount * 100)


def cents_to_money(cents: int) -> str:
    return f"{Decimal(cents) / Decimal(100):.2f}"


def parse_datetime(value: Any, field: str) -> datetime:
    if not isinstance(value, str):
        raise ValidationError(f"{field}必须是 ISO 8601 日期时间")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValidationError(f"{field}日期时间格式无效") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def validate_id_card(value: Any) -> str:
    card = required_text(value, "身份证号", 18).upper()
    if not _ID_CARD_PATTERN.fullmatch(card):
        raise ValidationError("身份证号格式无效（本演示仅支持18位中国居民身份证格式）")
    return card


def validate_phone(value: Any) -> str:
    phone = required_text(value, "手机号", 24)
    if not _PHONE_PATTERN.fullmatch(phone):
        raise ValidationError("联系方式格式无效")
    return phone


def parse_id(value: Any, field: str = "编号") -> int:
    return positive_integer(value, field)
