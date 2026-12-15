"""Runs any signal from bot/signals.py live, on daily closes, exactly as the backtester does.

Once per trading day (at the decision time for that market) it:
  1. appends today's close to its history (seeded from data_hist/<SYMBOL>.csv if present),
  2. computes the target exposure with the same signal function the backtester used,
  3. trades the difference between target and current quantity, if big enough to matter.
"""
from __future__ import annotations

import csv
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

from ..market_hours import ET, is_market_open, stock_close_time
from ..models import AssetClass, Instrument, Order, Position, Side
from ..signals import SIGNALS, vol_target
from .base import Strategy

DECIDE_BEFORE_CLOSE = timedelta(minutes=10)
MAX_HISTORY = 2000


class TargetWeight(Strategy):
    def __init__(self, instruments: list[Instrument], signal: str, signal_params: dict | None = None,
                 allocation: float = 10_000.0, min_trade_pct: float = 0.05, vol_target_annual: float | None = None,
                 history_dir: str | Path | None = "data_hist", name: str | None = None, **_ignored):
        super().__init__(instruments)
        if signal not in SIGNALS:
            raise ValueError(f"unknown signal {signal!r}; choose from {sorted(SIGNALS)}")
        self.signal, self.signal_params = signal, signal_params or {}
        self.name = name or f"tw:{signal}"
        self.allocation = allocation
        self.min_trade_pct = min_trade_pct
        self.vt = vol_target_annual
        self.closes: dict[str, list[float]] = {}
        self.last_day: dict[str, str] = {}
        self.last_seen: dict[str, tuple[str, float]] = {}   # symbol -> (UTC day, last price)
        self._synced: set[str] = set()
        for inst in instruments:
            self.closes[inst.symbol] = self._seed(inst, history_dir)

    @staticmethod
    def _seed(inst: Instrument, history_dir) -> list[float]:
        if not history_dir:
            return []
        p = Path(history_dir) / f"{inst.symbol}.csv"
        if not p.exists():
            return []
        rows = list(csv.DictReader(p.open()))
        return [float(r["close"]) for r in rows][-MAX_HISTORY:]

    # ---- persistence (so a restart doesn't lose the live-built history) ----
    def state(self) -> dict:
        return {"closes": {k: v[-MAX_HISTORY:] for k, v in self.closes.items()}, "last_day": self.last_day}

    def load_state(self, s: dict) -> None:
        self.closes.update(s.get("closes", {}))
        self.last_day.update(s.get("last_day", {}))

    # ---- decision timing ----
    @staticmethod
    def _utc_day(now: datetime) -> str:
        return now.astimezone(timezone.utc).date().isoformat()

    def _decision_due(self, inst: Instrument, now: datetime) -> tuple[bool, float | None]:
        """Returns (decide_now, completed_close_to_append_or_None)."""
        sym = inst.symbol
        if inst.asset_class == AssetClass.CRYPTO:
            prev = self.last_seen.get(sym)
            if prev and prev[0] != self._utc_day(now) and self.last_day.get(sym) != prev[0]:
                # UTC day rolled over: the last price of the previous day is its close.
                self.last_day[sym] = prev[0]
                return True, prev[1]
            return False, None
        et = now.astimezone(ET)
        day = et.date().isoformat()
        decide_at = (datetime.combine(et.date(), stock_close_time(et.date())) - DECIDE_BEFORE_CLOSE).time()
        if et.time() >= decide_at and is_market_open(inst.asset_class, now) and self.last_day.get(sym) != day:
            self.last_day[sym] = day
            return True, None
        return False, None

    def on_bar(self, instrument: Instrument, price: float, now: datetime,
               position: Position | None) -> list[Order]:
        sym = instrument.symbol
        decide, close = self._decision_due(instrument, now)
        self.last_seen[sym] = (self._utc_day(now), price)
        hist = self.closes.setdefault(sym, [])
        if decide:
            hist.append(close if close is not None else price)
            del hist[:-MAX_HISTORY]
            series = hist
        elif sym not in self._synced and hist:
            # First tick after start-up: line the position up with the signal now, using the
            # live price as a provisional close (not stored), instead of waiting for the next decision.
            series = hist + [price]
        else:
            return []
        self._synced.add(sym)
        return self._rebalance(instrument, series, price, position)

    def sleeve_equity(self, position: Position | None, price: float) -> float:
        """Allocation plus this sleeve's P&L, so exposure compounds exactly like the backtester.
        (Assumes one sleeve per symbol; fees are not subtracted.)"""
        if not position:
            return self.allocation
        return max(0.0, self.allocation + position.realized_pnl + position.unrealized_pnl(price))

    def _rebalance(self, instrument, hist, price, position) -> list[Order]:
        w = SIGNALS[self.signal](hist, **self.signal_params)
        if self.vt:
            w = vol_target(w, hist, target=self.vt, periods_per_year=365 if instrument.asset_class == AssetClass.CRYPTO else 252)
        target_w = w[-1] if w else 0.0

        unit_value = price * instrument.multiplier
        step = instrument.qty_step or 1.0
        equity = self.sleeve_equity(position, price)
        cur = position.qty if position else 0.0
        cur_w = cur * unit_value / equity if equity > 0 else 0.0
        # Trade only when the TARGET changes meaningfully, never because the price drifted:
        # entering, exiting, or a weight change bigger than the band.
        entering_or_exiting = (target_w == 0) != (cur == 0) or (target_w * cur < 0)
        if not entering_or_exiting and abs(target_w - cur_w) < self.min_trade_pct:
            return []
        target_qty = round(target_w * equity / unit_value / step) * step
        diff = target_qty - cur
        if abs(diff) < step / 2:
            return []
        side = Side.BUY if diff > 0 else Side.SELL
        return [Order(instrument=instrument, side=side, qty=round(abs(diff) / step) * step, strategy=self.name,
                      reason=f"{self.signal} target weight {target_w:+.2f} (was {cur_w:+.2f}) -> qty {target_qty:g}")]
