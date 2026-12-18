"""可注入时钟，便于边界时间测试。"""

from datetime import datetime, timezone
from typing import Callable


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Clock:
    def __init__(self, provider: Callable[[], datetime] = utc_now):
        self._provider = provider

    def now(self) -> datetime:
        value = self._provider()
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    def iso(self) -> str:
        return self.now().isoformat()
