"""Setup D: daily trend sleeves.

Out-of-sample research (docs/research/RESEARCH.md) found that slow trend rules on BTC,
ETH and SPY cut drawdowns a lot versus buy-and-hold while keeping most of the return. This
module trades those rules through the same OrderGateway, risk check and journal as the
day-trading setups, on separate paper accounts so the two styles never share limits.

Once per day, at the decision time for that market, the runner:
  1. computes the target weight (0..1) with the SAME signal function the backtester used,
  2. sizes the sleeve as allocation x account equity, compounded by the sleeve's own P&L,
  3. trades only when the target changes meaningfully: enter, exit, or a weight change
     bigger than min_trade_pct (so it never churns on price drift),
  4. every entry carries a wide disaster stop; the gateway enforces it on each bar.
"""
from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

from .config import SWING_SETUPS
from .gateway import OrderGateway
from .indicators import ET
from .market_hours import is_trading_day, stock_close_time
from .models import AssetClass, Signal
from .research.signals import SIGNALS, vol_target
from .risk import TrendRiskManager

SETUP = "D: Daily trend"
assert SETUP in SWING_SETUPS

HISTORY_DIR = Path(__file__).resolve().parents[1] / "data" / "history"
DECIDE_BEFORE_CLOSE = timedelta(minutes=10)   # stocks: decide 10 min before the (possibly early) close
CRYPTO_DECIDE_AFTER = time(0, 5)              # crypto: decide just after the UTC daily candle closes


@dataclass(frozen=True)
class TrendSleeve:
    symbol: str
    asset_class: AssetClass
    signal: str
    params: dict = field(default_factory=dict)
    allocation: float = 1.0           # share of its trend account's equity
    vol_target: float | None = None   # optional annualised volatility target

    def __post_init__(self):
        if self.signal not in SIGNALS:
            raise ValueError(f"unknown signal {self.signal!r}; choose from {sorted(SIGNALS)}")

    @property
    def label(self) -> str:
        args = ",".join(f"{k}={v}" for k, v in self.params.items())
        return f"{self.signal}({args})"


# The sleeves behind the "Trend bot (40/60)" portfolio in the research: out-of-sample
# May 2023 - Dec 2026 Sharpe 1.18, max drawdown 11%, vs buy-and-hold 0.60 / 36%.
DEFAULT_SLEEVES = {
    "trend-crypto": [
        TrendSleeve("BTC-USD", AssetClass.CRYPTO, "ema_trend_volnorm", {"fast": 10, "slow": 50}, 0.5),
        TrendSleeve("ETH-USD", AssetClass.CRYPTO, "ema_trend_volnorm", {"fast": 20, "slow": 100}, 0.5),
    ],
    "trend-stock": [
        TrendSleeve("SPY", AssetClass.STOCK, "trend_sma", {"n": 100}, 1.0),
    ],
}


def target_weight(sleeve: TrendSleeve, closes: list[float]) -> float:
    if not closes:
        return 0.0
    w = SIGNALS[sleeve.signal](closes, **sleeve.params)
    if sleeve.vol_target:
        ppy = 365 if sleeve.asset_class is AssetClass.CRYPTO else 252
        w = vol_target(w, closes, target=sleeve.vol_target, periods_per_year=ppy)
    return max(0.0, min(1.0, w[-1]))   # long-only, no leverage


def load_history(symbol: str, history_dir: str | Path | None = HISTORY_DIR) -> list[tuple[str, float]]:
    """(date, close) rows from data/history/<SYMBOL>.csv, oldest first. Empty if missing."""
    if not history_dir:
        return []
    p = Path(history_dir) / f"{symbol}.csv"
    if not p.exists():
        return []
    with p.open() as fh:
        return [(r["date"], float(r["close"])) for r in csv.DictReader(fh)]


def decision_session(asset_class: AssetClass, now: datetime) -> str | None:
    """The trading session a decision at `now` belongs to, or None if it is not decision time.

    crypto: after 00:05 UTC -> decides on the UTC day that just closed (yesterday's date).
    stocks: on an NYSE trading day, from close - 10 min until the close -> today's date.
    """
    if asset_class is AssetClass.CRYPTO:
        utc = now.astimezone(timezone.utc)
        if utc.time() < CRYPTO_DECIDE_AFTER:
            return None
        return (utc.date() - timedelta(days=1)).isoformat()
    et = now.astimezone(ET)
    d = et.date()
    if not is_trading_day(d):
        return None
    close = datetime.combine(d, stock_close_time(d))
    if (close - DECIDE_BEFORE_CLOSE).time() <= et.time() < close.time():
        return d.isoformat()
    return None


class TrendRunner:
    """Runs the sleeves of one trend account through its OrderGateway."""

    def __init__(self, gateway: OrderGateway, sleeves: list[TrendSleeve], min_trade_pct: float | None = None):
        if not isinstance(gateway.risk, TrendRiskManager):
            raise TypeError("a trend account's gateway must use TrendRiskManager")
        total = sum(s.allocation for s in sleeves)
        if total > 1.0 + 1e-9:
            raise ValueError(f"sleeve allocations add up to {total:.2f} (max 1.0)")
        for s in sleeves:
            if s.asset_class is not gateway.asset_class:
                raise ValueError(f"{s.symbol} is {s.asset_class.value}, account is {gateway.asset_class.value}")
        self.gw = gateway
        self.sleeves = {s.symbol: s for s in sleeves}
        self.min_trade_pct = gateway.risk.cfg.min_trade_pct if min_trade_pct is None else min_trade_pct

    # --- bookkeeping, all from the journal so it survives restarts -------------
    def open_trade(self, symbol: str):
        for t in self.gw.journal.open_trades(self.gw.account):
            if t["symbol"] == symbol and t["setup"] == SETUP:
                return t
        return None

    def sleeve_equity(self, sleeve: TrendSleeve, price: float) -> float:
        """allocation x account base equity + everything this sleeve has made or lost (after fees)."""
        eq = sleeve.allocation * self.gw.base_equity
        for t in self.gw.journal.closed_trades(self.gw.account):
            if t["symbol"] == sleeve.symbol and t["setup"] == SETUP:
                eq += t["pnl"] or 0.0
        t = self.open_trade(sleeve.symbol)
        if t is not None:
            eq += t["realized"] - t["fees"] + (price - t["entry"]) * t["remaining_qty"]
        return max(0.0, eq)

    def last_session(self, symbol: str) -> str | None:
        for e in self.gw.journal.events(self.gw.account, limit=500):
            if e["kind"] == "trend_decision" and e["symbol"] == symbol:
                return json.loads(e["detail"] or "{}").get("session")
        return None

    def waiting_after_stop(self, symbol: str) -> bool:
        """True if the sleeve's last trade hit its disaster stop and the signal has not gone flat since.

        A stop-out means the move was worse than the trend rule expects; buying straight back in
        at the next decision would just pay fees twice. Re-entry waits for a fresh trend.
        """
        for e in self.gw.journal.events(self.gw.account, limit=2000):
            if e["symbol"] != symbol:
                continue
            d = json.loads(e["detail"] or "{}")
            if e["kind"] == "trend_decision" and d.get("target", 1) <= 0:
                return False
            if e["kind"] == "entry":
                return False
            if e["kind"] == "exit" and d.get("reason") == "stop":
                return True
        return False

    # --- the decision -----------------------------------------------------
    def decide(self, symbol: str, closes: list[float], price: float, now: datetime,
               session: str | None = None) -> list[str]:
        """Line the position up with the signal. `closes` ends with the decision close."""
        sleeve = self.sleeves[symbol]
        gw = self.gw
        w = target_weight(sleeve, closes)
        t = self.open_trade(symbol)
        cur_qty = t["remaining_qty"] if t is not None else 0.0
        eq = self.sleeve_equity(sleeve, price)
        cur_w = cur_qty * price / eq if eq > 0 else 0.0
        out: list[str] = []
        why = f"{sleeve.label} target {w:.2f} (held {cur_w:.2f})"

        if w <= 0 and cur_qty > 0:
            out.append(gw.reduce(t["id"], cur_qty, price, f"trend off: {why}", now))
        elif w > 0 and cur_qty <= 0 and self.waiting_after_stop(symbol):
            out.append(f"{symbol}: target {w:.2f} but waiting for the trend to reset after a disaster stop")
        elif w > 0 and cur_qty <= 0:
            sig = Signal(symbol, sleeve.asset_class, SETUP, entry=price,
                         stop=gw.risk.disaster_stop(sleeve.asset_class, price),
                         target_notional=w * eq, ts=now, reason=why)
            d = gw.submit(sig, now, who="trend runner")
            out.append(str(d))
        elif w > 0 and abs(w - cur_w) >= self.min_trade_pct:
            target_qty = w * eq / price
            diff = target_qty - cur_qty
            if sleeve.asset_class is AssetClass.STOCK:
                diff = float(int(diff))   # whole shares, toward zero
            else:
                diff = int(diff * 1e6) / 1e6
            if diff > 0:
                if gw.killed_today(now):
                    out.append(f"{symbol}: wanted to add {diff:g} but the kill switch is on")
                else:
                    out.append(gw.scale_in(t["id"], diff, price, now, f"rebalance: {why}"))
            elif diff < 0:
                out.append(gw.reduce(t["id"], -diff, price, f"rebalance: {why}", now))
        gw.journal.log_event(gw.account, "trend_decision", symbol,
                             {"session": session, "target": round(w, 4), "held": round(cur_w, 4),
                              "price": price, "sleeve_equity": round(eq, 2), "actions": out}, ts=now)
        return out

    def status(self, closes_by_symbol: dict[str, list[float]], prices: dict[str, float]) -> list[dict]:
        rows = []
        for sym, s in self.sleeves.items():
            closes = closes_by_symbol.get(sym, [])
            px = prices.get(sym) or (closes[-1] if closes else 0.0)
            t = self.open_trade(sym)
            rows.append({
                "account": self.gw.account, "symbol": sym, "rule": s.label,
                "target": round(target_weight(s, closes), 3) if closes else None,
                "qty": t["remaining_qty"] if t else 0.0, "price": px,
                "sleeve_equity": round(self.sleeve_equity(s, px), 2) if px else None,
                "stop": t["stop"] if t else None,
            })
        return rows

