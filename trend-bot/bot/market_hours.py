"""When each asset class can trade. Crypto never closes; the rest follow US schedules.

NYSE holidays and 1pm early closes are computed by rule (no yearly list to maintain).
Futures are treated as closed on NYSE full holidays too. CME actually runs shortened
sessions on some of those days, so this is the conservative choice.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

from .models import AssetClass

ET = ZoneInfo("America/New_York")

STOCK_OPEN, STOCK_CLOSE = time(9, 30), time(16, 0)
# CME equity-index futures: Sun 18:00 -> Fri 17:00 ET, with a daily 17:00-18:00 halt.
FUT_HALT_START, FUT_HALT_END = time(17, 0), time(18, 0)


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


def is_market_open(asset_class: AssetClass, now: datetime) -> bool:
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    if asset_class == AssetClass.CRYPTO:
        return True

    et = now.astimezone(ET)
    wd, t = et.weekday(), et.time()  # Mon=0 .. Sun=6

    if asset_class in (AssetClass.STOCK, AssetClass.OPTION):
        if not is_trading_day(et.date()):
            return False
        return STOCK_OPEN <= t < stock_close_time(et.date())

    if asset_class == AssetClass.FUTURE:
        if et.date() in nyse_holidays(et.year):
            return False
        if wd == 5:                       # Saturday: closed
            return False
        if wd == 6:                       # Sunday: opens 18:00
            return t >= FUT_HALT_END
        if wd == 4:                       # Friday: closes 17:00
            return t < FUT_HALT_START
        return not (FUT_HALT_START <= t < FUT_HALT_END)

    return False
