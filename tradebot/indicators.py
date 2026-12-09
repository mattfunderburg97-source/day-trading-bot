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
