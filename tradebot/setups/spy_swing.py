"""SPY RSI(2) pullback swing: the rules, as pure functions (no data access, no orders).

Buy near the close when SPY is in an uptrend (above its 200-day average) and has dropped sharply
for a couple of days (2-day RSI under 10). Sell near the close on the first day SPY finishes above
its 5-day average, at a safety stop 4 x the 10-day average range below entry, or after 10 days.
Tested on SPY 5-minute bars 2019-2026, decided and filled at the 15:55 price (see
tradebot/research/rsi2_swing.py): positive on 2019-2023 and on the held-back 2024-2026.
"""
from __future__ import annotations

from dataclasses import dataclass, field

SETUP = "S: RSI(2) pullback"


@dataclass(frozen=True)
class SwingParams:
    rsi_max: float = 10.0
    trend_days: int = 200
    exit_sma_days: int = 5
    stop_atr: float = 4.0
    atr_days: int = 10
    max_hold_days: int = 10


@dataclass
class SwingCheck:
    rule: str
    ok: bool
    detail: str = ""


@dataclass
class SwingIdea:
    entry: float
    stop: float
    checks: list[SwingCheck] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return all(c.ok for c in self.checks)

    def reason(self) -> str:
        return "; ".join(f"{'PASS' if c.ok else 'FAIL'} {c.rule} ({c.detail})" for c in self.checks)


def rsi2(closes: list[float]) -> float:
    """Wilder-free 2-period RSI on the last three closes (the simple form used in the backtest)."""
    c = closes[-3:]
    gain = sum(max(c[k] - c[k - 1], 0.0) for k in (1, 2))
    loss = sum(max(c[k - 1] - c[k], 0.0) for k in (1, 2))
    return 100.0 if loss == 0 else 100.0 - 100.0 / (1.0 + gain / loss)


def atr(highs: list[float], lows: list[float], closes: list[float], n: int) -> float:
    """Average true range of the last n days (needs n+1 closes)."""
    trs = [max(highs[k], closes[k - 1]) - min(lows[k], closes[k - 1]) for k in range(len(closes) - n, len(closes))]
    return sum(trs) / n


def entry_idea(hist_c: list[float], hist_h: list[float], hist_l: list[float], price: float,
               p: SwingParams = SwingParams()) -> SwingIdea | None:
    """hist_*: completed daily bars before today (oldest first); price: SPY now (~15:55)."""
    if len(hist_c) < max(p.trend_days, p.atr_days + 1, 2):
        return None
    sma = sum(hist_c[-p.trend_days:]) / p.trend_days
    r = rsi2(hist_c[-2:] + [price])
    a = atr(hist_h, hist_l, hist_c, p.atr_days)
    stop = round(price - p.stop_atr * a, 2)
    return SwingIdea(entry=price, stop=stop, checks=[
        SwingCheck(f"uptrend: SPY above its {p.trend_days}-day average", price > sma, f"{price:.2f} vs {sma:.2f}"),
        SwingCheck(f"sharp dip: 2-day RSI under {p.rsi_max:g}", r < p.rsi_max, f"RSI {r:.1f}"),
        SwingCheck(f"safety stop {p.stop_atr:g} x {p.atr_days}-day range below", stop > 0, f"stop {stop:.2f}"),
    ])


def exit_reason(hist_c: list[float], price: float, days_held: int, p: SwingParams = SwingParams()) -> str | None:
    """Sell today? hist_c: completed daily closes before today."""
    sma5 = (sum(hist_c[-(p.exit_sma_days - 1):]) + price) / p.exit_sma_days
    if price > sma5:
        return f"closed above the {p.exit_sma_days}-day average ({price:.2f} > {sma5:.2f})"
    if days_held >= p.max_hold_days:
        return f"held {days_held} days (max {p.max_hold_days})"
    return None
