"""Daily-bar portfolio backtester for target-exposure signals.

Execution model (deliberately conservative)
- Decide at bar t's close. Fill:
    * crypto (24/7): at bar t's close (= the next bar's open in a continuous market)
    * stocks/ETFs:   at bar t+1's OPEN. The overnight gap is earned on the OLD position.
- Costs on every change in exposure: |delta weight| * equity * (fee + slippage).
- No leverage beyond what the signal asks for; cash earns 0%.
"""
from __future__ import annotations

import csv
import math
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Bars:
    symbol: str
    dates: list[str]
    open: list[float]
    close: list[float]
    continuous: bool                      # True for 24/7 markets (crypto)

    @property
    def periods_per_year(self) -> int:
        return 365 if self.continuous else 252

    def slice(self, start: int, end: int) -> "Bars":
        return Bars(self.symbol, self.dates[start:end], self.open[start:end], self.close[start:end], self.continuous)


def load_bars(path: str | Path, continuous: bool | None = None) -> Bars:
    p = Path(path)
    rows = list(csv.DictReader(p.open()))
    sym = p.stem
    if continuous is None:
        continuous = sym.endswith("-USD")
    return Bars(sym, [r["date"] for r in rows], [float(r["open"]) for r in rows],
                [float(r["close"]) for r in rows], continuous)


@dataclass
class Result:
    symbol: str
    name: str
    equity: list[float]
    dates: list[str]
    weights: list[float]
    costs_paid: float
    trades: list[float] = field(default_factory=list)   # return of each completed round trip
    periods_per_year: int = 365

    # ---- metrics ----
    @property
    def total_return(self):
        return self.equity[-1] / self.equity[0] - 1

    @property
    def years(self):
        return max((len(self.equity) - 1) / self.periods_per_year, 1e-9)

    @property
    def cagr(self):
        return (self.equity[-1] / self.equity[0]) ** (1 / self.years) - 1 if self.equity[-1] > 0 else -1.0

    def _rets(self):
        return [self.equity[i] / self.equity[i - 1] - 1 for i in range(1, len(self.equity))]

    @property
    def vol(self):
        r = self._rets()
        m = sum(r) / len(r)
        return math.sqrt(sum((x - m) ** 2 for x in r) / (len(r) - 1)) * math.sqrt(self.periods_per_year)

    @property
    def sharpe(self):
        r = self._rets()
        m = sum(r) / len(r)
        sd = math.sqrt(sum((x - m) ** 2 for x in r) / (len(r) - 1))
        return 0.0 if sd == 0 else m / sd * math.sqrt(self.periods_per_year)

    @property
    def max_drawdown(self):
        peak, mdd = self.equity[0], 0.0
        for v in self.equity:
            peak = max(peak, v)
            mdd = max(mdd, 1 - v / peak)
        return mdd

    @property
    def exposure(self):
        return sum(1 for w in self.weights if abs(w) > 1e-9) / len(self.weights)

    @property
    def win_rate(self):
        return sum(1 for t in self.trades if t > 0) / len(self.trades) if self.trades else 0.0

    def summary(self) -> dict:
        return {"symbol": self.symbol, "strategy": self.name, "start": self.dates[0], "end": self.dates[-1],
                "cagr": self.cagr, "vol": self.vol, "sharpe": self.sharpe, "max_dd": self.max_drawdown,
                "calmar": self.cagr / self.max_drawdown if self.max_drawdown else 0.0,
                "exposure": self.exposure, "trades": len(self.trades), "win_rate": self.win_rate,
                "costs_pct": self.costs_paid / self.equity[0], "total_return": self.total_return}


def run(bars: Bars, weights: list[float], name: str, cost_per_side: float) -> Result:
    """Simulate holding `weights[t]` (decided at close t) with the execution model above."""
    if len(weights) != len(bars.close):
        raise ValueError("weights and bars differ in length")
    c, o = bars.close, bars.open
    eq = [1.0]
    held = 0.0                 # exposure actually held during the next interval
    costs = 0.0
    trades: list[float] = []
    entry_eq = None
    for t in range(len(c) - 1):
        target = max(-1.0, min(1.0, weights[t]))
        e = eq[-1]
        if bars.continuous:
            # trade at close t, then earn close t -> close t+1
            cost = abs(target - held) * e * cost_per_side
            e -= cost
            costs += cost
            held_prev, held = held, target
            e *= 1 + held * (c[t + 1] / c[t] - 1)
        else:
            # overnight on old position, trade at open t+1, then intraday on new one
            e *= 1 + held * (o[t + 1] / c[t] - 1)
            cost = abs(target - held) * e * cost_per_side
            e -= cost
            costs += cost
            held_prev, held = held, target
            e *= 1 + held * (c[t + 1] / o[t + 1] - 1)
        # round-trip bookkeeping (flat -> in -> flat)
        if held_prev == 0 and held != 0:
            entry_eq = eq[-1]
        elif held_prev != 0 and held == 0 and entry_eq:
            trades.append(e / entry_eq - 1)
            entry_eq = None
        eq.append(max(e, 0.0))
        if e <= 0:
            eq += [0.0] * (len(c) - len(eq))
            break
    return Result(bars.symbol, name, eq, bars.dates, list(weights), costs, trades, bars.periods_per_year)
