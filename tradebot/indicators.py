from __future__ import annotations

from datetime import datetime
from typing import Callable, Sequence
from zoneinfo import ZoneInfo

from .models import Bar

ET = ZoneInfo("America/New_York")


def ema(values: Sequence[float], period: int) -> list[float | None]:
    out: list[float | None] = []
    k = 2 / (period + 1)
    prev: float | None = None
    for i, v in enumerate(values):
        if i + 1 < period:
            out.append(None)
            continue
        if prev is None:
            prev = sum(values[i + 1 - period : i + 1]) / period
        else:
            prev = v * k + prev * (1 - k)
        out.append(prev)
    return out


def et_date(ts: datetime):
    return ts.astimezone(ET).date()


def utc_date(ts: datetime):
    return ts.date()


def vwap(bars: Sequence[Bar], session_key: Callable[[datetime], object] = et_date) -> list[float]:
    """Session-anchored VWAP using typical price. Resets when session_key changes."""
    out: list[float] = []
    pv = vol = 0.0
    cur = None
    for b in bars:
        key = session_key(b.ts)
        if key != cur:
            cur, pv, vol = key, 0.0, 0.0
        tp = (b.high + b.low + b.close) / 3
        pv += tp * b.volume
        vol += b.volume
        out.append(pv / vol if vol else b.close)
    return out


def to_et_hm(ts: datetime) -> str:
    return ts.astimezone(ET).strftime("%H:%M")


def resample(bars: Sequence[Bar], minutes: int) -> list[Bar]:
    """Aggregate bars into buckets of `minutes`, aligned to UTC epoch."""
    out: list[Bar] = []
    bucket: list[Bar] = []
    cur_key = None
    for b in bars:
        key = int(b.ts.timestamp()) // (minutes * 60)
        if cur_key is not None and key != cur_key:
            out.append(_merge(bucket))
            bucket = []
        cur_key = key
        bucket.append(b)
    if bucket:
        out.append(_merge(bucket))
    return out


def _merge(bs: list[Bar]) -> Bar:
    return Bar(
        ts=bs[0].ts,
        open=bs[0].open,
        high=max(b.high for b in bs),
        low=min(b.low for b in bs),
        close=bs[-1].close,
        volume=sum(b.volume for b in bs),
    )


# --- extra indicators for the chart-strategy library (setups/chart.py) ------
def sma(values: Sequence[float], period: int) -> list[float | None]:
    out: list[float | None] = []
    s = 0.0
    for i, v in enumerate(values):
        s += v
        if i >= period:
            s -= values[i - period]
        out.append(s / period if i + 1 >= period else None)
    return out


def rsi(values: Sequence[float], period: int = 14) -> list[float | None]:
    """Wilder's RSI."""
    out: list[float | None] = [None] * len(values)
    if len(values) <= period:
        return out
    gains = losses = 0.0
    for i in range(1, period + 1):
        d = values[i] - values[i - 1]
        gains += max(d, 0.0)
        losses += max(-d, 0.0)
    ag, al = gains / period, losses / period
    out[period] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    for i in range(period + 1, len(values)):
        d = values[i] - values[i - 1]
        ag = (ag * (period - 1) + max(d, 0.0)) / period
        al = (al * (period - 1) + max(-d, 0.0)) / period
        out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def atr(bars: Sequence[Bar], period: int = 14) -> list[float | None]:
    """Wilder's average true range."""
    out: list[float | None] = [None] * len(bars)
    trs = []
    for i, b in enumerate(bars):
        tr = b.high - b.low if i == 0 else max(b.high - b.low, abs(b.high - bars[i - 1].close),
                                               abs(b.low - bars[i - 1].close))
        trs.append(tr)
        if i + 1 == period:
            out[i] = sum(trs) / period
        elif i + 1 > period:
            out[i] = (out[i - 1] * (period - 1) + tr) / period
    return out


def bollinger(values: Sequence[float], period: int = 20, k: float = 2.0):
    """(middle, upper, lower) lists; None until `period` values."""
    mid = sma(values, period)
    up: list[float | None] = []
    lo: list[float | None] = []
    for i, m in enumerate(mid):
        if m is None:
            up.append(None)
            lo.append(None)
            continue
        w = values[i + 1 - period: i + 1]
        sd = (sum((x - m) ** 2 for x in w) / period) ** 0.5
        up.append(m + k * sd)
        lo.append(m - k * sd)
    return mid, up, lo


def macd(values: Sequence[float], fast: int = 12, slow: int = 26, signal: int = 9):
    """(macd_line, signal_line) lists; None while warming up."""
    ef, es = ema(values, fast), ema(values, slow)
    line = [f - s if f is not None and s is not None else None for f, s in zip(ef, es)]
    first = next((i for i, v in enumerate(line) if v is not None), len(line))
    sig_part = ema([v for v in line[first:]], signal)
    sig = [None] * first + sig_part
    return line, sig
