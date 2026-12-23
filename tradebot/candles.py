"""Candlestick patterns, as plain functions of the last few bars.

Each function looks at bars ending with the last CLOSED bar and returns True/False.
`bullish_signal` / `bearish_signal` return the name of the first pattern that fires (or None),
so a trade's checklist can say *which* candle confirmed it.

Definitions (all on one timeframe, usually 5-minute):
- engulfing: the last body fully covers the previous body, opposite colour
- hammer: long lower wick (>= 2x body), small upper wick, closes in the top third
- shooting star: the mirror of a hammer
- strong close: body >= 60% of the range and closes in the top (bottom) 20%
- inside-bar break: the bar before last sat inside its predecessor, the last bar closes beyond it
- doji: body <= 10% of the range (indecision; never a trigger by itself)
"""
from __future__ import annotations

from typing import Sequence

from .models import Bar


def body(b: Bar) -> float:
    return abs(b.close - b.open)


def rng(b: Bar) -> float:
    return b.high - b.low


def upper_wick(b: Bar) -> float:
    return b.high - max(b.open, b.close)


def lower_wick(b: Bar) -> float:
    return min(b.open, b.close) - b.low


def red(b: Bar) -> bool:
    return b.close < b.open


def doji(b: Bar) -> bool:
    return rng(b) > 0 and body(b) <= 0.1 * rng(b)


def bullish_engulfing(bars: Sequence[Bar]) -> bool:
    if len(bars) < 2:
        return False
    p, c = bars[-2], bars[-1]
    return red(p) and c.green and c.close >= p.open and c.open <= p.close and body(c) > body(p)


def bearish_engulfing(bars: Sequence[Bar]) -> bool:
    if len(bars) < 2:
        return False
    p, c = bars[-2], bars[-1]
    return p.green and red(c) and c.close <= p.open and c.open >= p.close and body(c) > body(p)


def hammer(bars: Sequence[Bar]) -> bool:
    c = bars[-1]
    r = rng(c)
    if r <= 0:
        return False
    b = max(body(c), r * 0.05)
    return lower_wick(c) >= 2 * b and upper_wick(c) <= b and (c.close - c.low) >= 0.66 * r


def shooting_star(bars: Sequence[Bar]) -> bool:
    c = bars[-1]
    r = rng(c)
    if r <= 0:
        return False
    b = max(body(c), r * 0.05)
    return upper_wick(c) >= 2 * b and lower_wick(c) <= b and (c.high - c.close) >= 0.66 * r


def strong_bull_close(bars: Sequence[Bar]) -> bool:
    c = bars[-1]
    r = rng(c)
    return r > 0 and c.green and body(c) >= 0.6 * r and (c.high - c.close) <= 0.2 * r


def strong_bear_close(bars: Sequence[Bar]) -> bool:
    c = bars[-1]
    r = rng(c)
    return r > 0 and red(c) and body(c) >= 0.6 * r and (c.close - c.low) <= 0.2 * r


def inside_bar_break_up(bars: Sequence[Bar]) -> bool:
    if len(bars) < 3:
        return False
    m, i, c = bars[-3], bars[-2], bars[-1]
    return i.high <= m.high and i.low >= m.low and c.close > i.high and c.green


def inside_bar_break_down(bars: Sequence[Bar]) -> bool:
    if len(bars) < 3:
        return False
    m, i, c = bars[-3], bars[-2], bars[-1]
    return i.high <= m.high and i.low >= m.low and c.close < i.low and red(c)


BULLISH = (
    ("bullish engulfing", bullish_engulfing),
    ("hammer", hammer),
    ("inside-bar break up", inside_bar_break_up),
    ("strong green close", strong_bull_close),
)
BEARISH = (
    ("bearish engulfing", bearish_engulfing),
    ("shooting star", shooting_star),
    ("inside-bar break down", inside_bar_break_down),
    ("strong red close", strong_bear_close),
)
# Reversal-only subsets (for bounces off a level, momentum closes don't count)
BULLISH_REVERSAL = BULLISH[:2]
BEARISH_REVERSAL = BEARISH[:2]


def first_match(bars: Sequence[Bar], patterns) -> str | None:
    for name, fn in patterns:
        if fn(bars):
            return name
    return None


def bullish_signal(bars: Sequence[Bar], reversal_only: bool = False) -> str | None:
    return first_match(bars, BULLISH_REVERSAL if reversal_only else BULLISH)


def bearish_signal(bars: Sequence[Bar], reversal_only: bool = False) -> str | None:
    return first_match(bars, BEARISH_REVERSAL if reversal_only else BEARISH)
