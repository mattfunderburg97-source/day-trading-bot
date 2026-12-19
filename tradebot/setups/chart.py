"""Chart-strategy library: the classic signals most open-source bots ship as samples
(Freqtrade/Jesse-style EMA cross, RSI reversion, Bollinger bounce, MACD cross, Donchian
breakout), written for this bot. Long only.

Every strategy works on any bar size and any symbol, decides on the last CLOSED bar, and
uses the same exits so results are comparable: stop = entry - 1.5 ATR(14), final target 2R
(the gateway also takes half at 2R and, in the explore profile, trails the stop).
These are experiments for paper data collection, not rulebook setups: judge each one on
its own journal stats (20+ trades) before trusting it.
"""
from __future__ import annotations

from typing import Callable, Sequence

from ..indicators import atr, bollinger, ema, macd, rsi
from ..models import AssetClass, Bar, Signal

ATR_STOP = 1.5


def _signal(bars: Sequence[Bar], symbol: str, asset: AssetClass, setup: str, reason: str,
            hold_hours: float | None) -> tuple[Signal | None, str]:
    a = atr(bars, 14)[-1]
    if not a or a <= 0:
        return None, "ATR not ready"
    entry = bars[-1].close
    stop = entry - ATR_STOP * a
    if stop <= 0:
        return None, "ATR stop below zero"
    nd = 2 if asset is AssetClass.STOCK else 8
    entry_r, stop_r = round(entry, nd), round(stop, nd)
    if stop_r >= entry_r:
        return None, "stop rounds to entry"
    return Signal(symbol=symbol, asset_class=asset, setup=setup, entry=entry_r, stop=stop_r,
                  target2=round(entry_r + 2 * (entry_r - stop_r), nd), ts=bars[-1].ts, reason=reason,
                  time_stop_hours=hold_hours), "signal"


def ema_cross(bars, symbol, asset, hold_hours=None):
    """E: EMA 9 crosses above EMA 21 on the last bar, with price above EMA 50 (trend filter)."""
    setup = "E: EMA cross"
    if len(bars) < 60:
        return None, f"need 60 bars, have {len(bars)}"
    c = [b.close for b in bars]
    f, s, t = ema(c, 9), ema(c, 21), ema(c, 50)
    if not (f[-2] <= s[-2] and f[-1] > s[-1]):
        return None, "no fresh 9/21 EMA cross up"
    if c[-1] <= t[-1]:
        return None, "below EMA 50"
    return _signal(bars, symbol, asset, setup, f"EMA9 {f[-1]:.6g} crossed EMA21 {s[-1]:.6g}, above EMA50", hold_hours)


def rsi_reversion(bars, symbol, asset, hold_hours=None):
    """F: RSI(14) climbs back above 30 after being oversold, on a green bar."""
    setup = "F: RSI reversion"
    if len(bars) < 30:
        return None, f"need 30 bars, have {len(bars)}"
    r = rsi([b.close for b in bars], 14)
    if r[-2] is None or not (r[-2] < 30 <= r[-1]):
        return None, "RSI not crossing up through 30"
    if not bars[-1].green:
        return None, "last bar not green"
    return _signal(bars, symbol, asset, setup, f"RSI back above 30 ({r[-2]:.0f} -> {r[-1]:.0f})", hold_hours)


def bollinger_bounce(bars, symbol, asset, hold_hours=None):
    """G: previous close below the lower Bollinger band (20, 2), last close back inside, green."""
    setup = "G: Bollinger bounce"
    if len(bars) < 30:
        return None, f"need 30 bars, have {len(bars)}"
    c = [b.close for b in bars]
    _, _, lo = bollinger(c, 20, 2.0)
    if lo[-2] is None or not (c[-2] < lo[-2] and c[-1] > lo[-1] and bars[-1].green):
        return None, "no close back inside the lower band"
    return _signal(bars, symbol, asset, setup, f"closed back above lower band {lo[-1]:.6g}", hold_hours)


def macd_cross(bars, symbol, asset, hold_hours=None):
    """H: MACD(12,26,9) line crosses above its signal line while price is above EMA 50."""
    setup = "H: MACD cross"
    if len(bars) < 60:
        return None, f"need 60 bars, have {len(bars)}"
    c = [b.close for b in bars]
    line, sig = macd(c)
    t = ema(c, 50)
    if None in (line[-2], sig[-2]) or not (line[-2] <= sig[-2] and line[-1] > sig[-1]):
        return None, "no MACD cross up"
    if c[-1] <= t[-1]:
        return None, "below EMA 50"
    return _signal(bars, symbol, asset, setup, f"MACD {line[-1]:.4g} crossed signal {sig[-1]:.4g}", hold_hours)


def donchian_breakout(bars, symbol, asset, hold_hours=None):
    """I: close breaks above the highest high of the previous 20 bars (turtle-style), volume above average."""
    setup = "I: Donchian breakout"
    if len(bars) < 30:
        return None, f"need 30 bars, have {len(bars)}"
    prior = bars[-21:-1]
    hi = max(b.high for b in prior)
    if not (bars[-1].close > hi and bars[-2].close <= hi):
        return None, "no fresh 20-bar breakout"
    avg_v = sum(b.volume for b in prior) / len(prior)
    if avg_v > 0 and bars[-1].volume < avg_v:
        return None, "breakout on below-average volume"
    return _signal(bars, symbol, asset, setup, f"close {bars[-1].close:.6g} above 20-bar high {hi:.6g}", hold_hours)


def pivots(bars: Sequence[Bar], k: int = 3) -> tuple[list[float], list[float]]:
    """Swing highs and lows: a bar whose high (low) beats the k bars on each side.
    Only bars with k bars after them count, so the result never peeks at the future."""
    highs, lows = [], []
    for i in range(k, len(bars) - k):
        win = bars[i - k:i + k + 1]
        # the extreme of its window, and strictly beyond the bars before it (a tie counts once)
        if bars[i].high == max(b.high for b in win) and bars[i].high > max(b.high for b in win[:k]):
            highs.append(bars[i].high)
        if bars[i].low == min(b.low for b in win) and bars[i].low < min(b.low for b in win[:k]):
            lows.append(bars[i].low)
    return highs, lows


CEILING_LOOKBACK = 120   # bars the ceiling and floor are measured over
CEILING_PIVOTS = 5       # average of the last N swing highs (lows)
CEILING_MIN_R = 1.0      # the ceiling must be at least 1R above entry


def ceiling_target(bars, symbol, asset, hold_hours=None):
    """J: buy the bounce off the average floor, take profit at the average ceiling.

    Ceiling = mean of the last 5 swing highs over 120 bars; floor = mean of the last 5 swing
    lows. Entry: the previous bar dipped into the bottom quarter of that channel and the last
    bar closed green, back up, still in the lower half. Stop: below the dip (or the floor),
    less half an ATR. Target: the ceiling, where the gateway sells everything automatically.
    """
    setup = "J: ceiling target"
    if len(bars) < 60:
        return None, f"need 60 bars, have {len(bars)}"
    win = bars[-CEILING_LOOKBACK:]
    highs, lows = pivots(win)
    if len(highs) < 3 or len(lows) < 3:
        return None, "not enough swing highs/lows to measure a channel"
    ceiling = sum(highs[-CEILING_PIVOTS:]) / len(highs[-CEILING_PIVOTS:])
    floor = sum(lows[-CEILING_PIVOTS:]) / len(lows[-CEILING_PIVOTS:])
    width = ceiling - floor
    a = atr(bars, 14)[-1]
    if not a or width <= 2 * a:
        return None, "channel too narrow (under 2 ATR)"
    last, prev = bars[-1], bars[-2]
    if prev.low > floor + 0.25 * width:
        return None, "no dip into the bottom quarter of the channel"
    if not (last.green and last.close > prev.close):
        return None, "no green bounce bar"
    if last.close > floor + 0.5 * width:
        return None, "already past the middle of the channel"
    nd = 2 if asset is AssetClass.STOCK else 8
    entry = round(last.close, nd)
    stop = round(min(min(b.low for b in bars[-3:]), floor) - 0.5 * a, nd)
    target = round(ceiling, nd)
    if stop <= 0 or stop >= entry:
        return None, "bad stop"
    rr = (target - entry) / (entry - stop)
    if rr < CEILING_MIN_R:
        return None, f"ceiling only {rr:.1f}R away"
    return Signal(symbol=symbol, asset_class=asset, setup=setup, entry=entry, stop=stop, target2=target,
                  ts=last.ts, time_stop_hours=hold_hours,
                  reason=f"bounce off floor {floor:.6g}; avg ceiling {ceiling:.6g} is {rr:.1f}R away"), "signal"


Strategy = Callable[..., tuple]
CHART_STRATEGIES: dict[str, Strategy] = {
    "E": ema_cross, "F": rsi_reversion, "G": bollinger_bounce, "H": macd_cross, "I": donchian_breakout,
    "J": ceiling_target,
}
