from __future__ import annotations

from datetime import datetime, timedelta, timezone

from tradebot.models import Bar

UTC = timezone.utc


def bar(ts, o, h, l, c, v=1000.0):
    return Bar(ts, o, h, l, c, v)


def flat_series(start: datetime, n: int, minutes: int, price: float = 105.0, vol: float = 1000.0):
    return [bar(start + timedelta(minutes=minutes * i), price, price + 1, price - 1, price, vol) for i in range(n)]


# 2026-12-08 is a Tuesday; 9:30 ET = 14:30 UTC in December (EST).
TUE_0930_ET = datetime(2026, 12, 8, 14, 30, tzinfo=UTC)


def et(h: int, m: int, day: int = 8) -> datetime:
    return datetime(2026, 12, day, h + 5, m, tzinfo=UTC)
