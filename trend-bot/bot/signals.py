"""Signal library: each signal turns a price history into a TARGET EXPOSURE per bar.

    weights[t] in [-1, 1] = fraction of the allocated capital to hold after seeing bar t's close.

Rules
- Causal: weights[t] may only use closes[0..t]. tests/test_signals.py checks this by
  truncating the history and confirming earlier weights never change.
- The SAME functions drive the backtester and the live bot (bot/strategies/target_weight.py),
  so what you test is what trades.
"""
from __future__ import annotations

import math
from typing import Callable

# ---------------- indicators (all causal, None until enough data) ----------------


def sma(x: list[float], n: int) -> list[float | None]:
    out, s = [], 0.0
    for i, v in enumerate(x):
        s += v
        if i >= n:
            s -= x[i - n]
        out.append(s / n if i >= n - 1 else None)
    return out


def ema(x: list[float], n: int) -> list[float | None]:
    a, out, e = 2 / (n + 1), [], None
    for i, v in enumerate(x):
        e = v if e is None else a * v + (1 - a) * e
        out.append(e if i >= n - 1 else None)
    return out


def rsi(x: list[float], n: int) -> list[float | None]:
    """Wilder's RSI."""
    out: list[float | None] = [None] * len(x)
    gain = loss = 0.0
    for i in range(1, len(x)):
        ch = x[i] - x[i - 1]
        g, l = max(ch, 0.0), max(-ch, 0.0)
        if i <= n:
            gain += g / n
            loss += l / n
        else:
            gain = (gain * (n - 1) + g) / n
            loss = (loss * (n - 1) + l) / n
        if i >= n:
            out[i] = 100.0 if loss == 0 else 100 - 100 / (1 + gain / loss)
    return out


def rolling_max(x, n):
    return [max(x[i - n + 1:i + 1]) if i >= n - 1 else None for i in range(len(x))]


def rolling_min(x, n):
    return [min(x[i - n + 1:i + 1]) if i >= n - 1 else None for i in range(len(x))]


def realized_vol(x: list[float], n: int, periods_per_year: int) -> list[float | None]:
    """Annualized stdev of daily log returns over n bars."""
    r = [None] + [math.log(x[i] / x[i - 1]) for i in range(1, len(x))]
    out: list[float | None] = []
    for i in range(len(x)):
        if i < n:
            out.append(None)
            continue
        w = r[i - n + 1:i + 1]
        m = sum(w) / n
        out.append(math.sqrt(sum((v - m) ** 2 for v in w) / (n - 1)) * math.sqrt(periods_per_year))
    return out


# ---------------- signals ----------------
# Signature: fn(closes, **params) -> list[float] (same length as closes)


def buy_hold(c, **_):
    return [1.0] * len(c)


def trend_sma(c, n=200, short=False, **_):
    """Faber-style trend filter: long above the n-day average, flat (or short) below."""
    m = sma(c, n)
    return [0.0 if v is None else (1.0 if p > v else (-1.0 if short else 0.0)) for p, v in zip(c, m)]


def sma_cross(c, fast=50, slow=200, short=False, **_):
    f, s = sma(c, fast), sma(c, slow)
    return [0.0 if a is None or b is None else (1.0 if a > b else (-1.0 if short else 0.0)) for a, b in zip(f, s)]


def donchian(c, entry=55, exit=20, short=False, **_):
    """Turtle-style breakout: go long on a new `entry`-day high, exit on an `exit`-day low."""
    hi, lo = rolling_max(c, entry), rolling_min(c, exit)
    ehi, elo = rolling_max(c, exit), rolling_min(c, entry)
    w, pos = [], 0.0
    for i, p in enumerate(c):
        if i > 0 and hi[i - 1] is not None:
            # compare to the PREVIOUS window so today's close can break it
            if pos <= 0 and p > hi[i - 1]:
                pos = 1.0
            elif pos > 0 and p < lo[i - 1]:
                pos = 0.0
            if short:
                if pos >= 0 and p < elo[i - 1]:
                    pos = -1.0
                elif pos < 0 and p > ehi[i - 1]:
                    pos = 0.0
        w.append(pos)
    return w


def tsmom(c, lookbacks=(21, 63, 126, 252), short=False, **_):
    """Time-series momentum ensemble: average of sign(past return) over several lookbacks.
    Gives fractional exposure (e.g. 3 of 4 lookbacks up -> 0.5 net if short allowed, 0.75 if long-only)."""
    lbs = tuple(lookbacks)
    w = []
    for i, p in enumerate(c):
        if i < max(lbs):
            w.append(0.0)
            continue
        votes = [1.0 if p > c[i - lb] else (-1.0 if short else 0.0) for lb in lbs]
        w.append(sum(votes) / len(votes))
    return w


def rsi2_reversion(c, rsi_n=2, entry=10, trend_n=200, exit_n=5, **_):
    """Connors-style dip buying: RSI(2) below `entry` while above the 200-day average;
    exit when the close rises above the 5-day average."""
    r, t, x = rsi(c, rsi_n), sma(c, trend_n), sma(c, exit_n)
    w, pos = [], 0.0
    for i, p in enumerate(c):
        if t[i] is None or r[i] is None:
            w.append(0.0)
            continue
        if pos == 0 and r[i] < entry and p > t[i]:
            pos = 1.0
        elif pos > 0 and p > x[i]:
            pos = 0.0
        w.append(pos)
    return w


def ema_trend_volnorm(c, fast=20, slow=100, **_):
    """EMA spread normalized by price volatility, squashed to [0, 1] (long-only)."""
    f, s = ema(c, fast), ema(c, slow)
    w = []
    for i, p in enumerate(c):
        if f[i] is None or s[i] is None or i < 60:
            w.append(0.0)
            continue
        rets = [c[j] / c[j - 1] - 1 for j in range(i - 59, i + 1)]
        sd = math.sqrt(sum(v * v for v in rets) / len(rets)) * p or 1e-9
        z = (f[i] - s[i]) / sd
        w.append(max(0.0, min(1.0, z / 4)))
    return w


SIGNALS: dict[str, Callable] = {
    "buy_hold": buy_hold, "trend_sma": trend_sma, "sma_cross": sma_cross, "donchian": donchian,
    "tsmom": tsmom, "rsi2_reversion": rsi2_reversion, "ema_trend_volnorm": ema_trend_volnorm,
}


def vol_target(weights: list[float], c: list[float], target=0.20, n=20, periods_per_year=365,
               max_leverage=1.0) -> list[float]:
    """Scale exposure so expected annual volatility ~= target (never above max_leverage)."""
    rv = realized_vol(c, n, periods_per_year)
    out = []
    for w, v in zip(weights, rv):
        scale = 0.0 if not v else min(max_leverage, target / v)
        out.append(w * scale)
    return out
