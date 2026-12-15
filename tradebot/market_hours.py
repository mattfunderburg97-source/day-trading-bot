"""US stock-market calendar: NYSE holidays and 1pm early closes, computed by rule.

No yearly list to maintain. Used by the rulebook session gates (entries and the
end-of-day flatten move earlier on early-close days) and by the daily trend sleeves.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from functools import lru_cache

from .indicators import ET

STOCK_OPEN, STOCK_CLOSE = time(9, 30), time(16, 0)


def _nth_weekday(year, month, weekday, n):
    d = date(year, month, 1)
    d += timedelta(days=(weekday - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def _last_weekday(year, month, weekday):
    d = date(year, month + 1, 1) - timedelta(days=1) if month < 12 else date(year, 12, 31)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def _easter(year):  # Anonymous Gregorian algorithm
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l_ = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l_) // 451
    month = (h + l_ - 7 * m + 114) // 31
    day = (h + l_ - 7 * m + 114) % 31 + 1
    return date(year, month, day)


def _observed(d):
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


@lru_cache(maxsize=None)
def nyse_holidays(year: int) -> frozenset:
    h = {
        _nth_weekday(year, 1, 0, 3),               # MLK Day
        _nth_weekday(year, 2, 0, 3),               # Presidents Day
        _easter(year) - timedelta(days=2),         # Good Friday
        _last_weekday(year, 5, 0),                 # Memorial Day
        _observed(date(year, 7, 4)),               # Independence Day
        _nth_weekday(year, 9, 0, 1),               # Labor Day
        _nth_weekday(year, 11, 3, 4),              # Thanksgiving
        _observed(date(year, 12, 25)),             # Christmas
    }
    if year >= 2022:
        h.add(_observed(date(year, 6, 19)))        # Juneteenth
    ny = date(year, 1, 1)
    if ny.weekday() != 5:                          # NYSE skips observing New Year on Fri Dec 31
        h.add(_observed(ny))
    return frozenset(h)


@lru_cache(maxsize=None)
def nyse_early_closes(year: int) -> frozenset:
    """1:00pm ET closes: day after Thanksgiving, Christmas Eve, and July 3 (when they are trading days)."""
    days = {_nth_weekday(year, 11, 3, 4) + timedelta(days=1), date(year, 12, 24)}
    jul3 = date(year, 7, 3)
    if jul3.weekday() < 5 and _observed(date(year, 7, 4)) != jul3:
        days.add(jul3)
    return frozenset(d for d in days if d.weekday() < 5 and d not in nyse_holidays(year))


def is_trading_day(d: date) -> bool:
    return d.weekday() < 5 and d not in nyse_holidays(d.year)


def stock_close_time(d: date) -> time:
    return time(13, 0) if d in nyse_early_closes(d.year) else STOCK_CLOSE


def is_stock_market_open(now: datetime) -> bool:
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    et = now.astimezone(ET)
    return is_trading_day(et.date()) and STOCK_OPEN <= et.time() < stock_close_time(et.date())


def shift_for_early_close(hhmm: str, d: date) -> str:
    """Move a regular-session "HH:MM" ET time earlier by however much the close is early that day.

    15:55 flatten -> 12:55 and 15:30 last entry -> 12:30 on a 1pm close; unchanged on normal days.
    """
    early = (datetime.combine(d, STOCK_CLOSE) - datetime.combine(d, stock_close_time(d)))
    if not early:
        return hhmm
    h, m = map(int, hhmm.split(":"))
    return (datetime.combine(d, time(h, m)) - early).strftime("%H:%M")
