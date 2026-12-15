"""Example strategy: moving-average crossover with a stop-loss.

Goes long when the fast average crosses above the slow one; exits when it crosses back
or the stop is hit. If shorting is enabled (futures by default) it goes short on the
opposite cross. This is a placeholder to exercise the plumbing, not a proven edge.
"""
from __future__ import annotations

from collections import deque
from datetime import datetime

from ..models import AssetClass, Instrument, Order, Position, Side
from .base import Strategy


class SmaCross(Strategy):
    name = "sma_cross"

    def __init__(self, instruments: list[Instrument], fast: int = 20, slow: int = 60,
                 qty: dict[str, float] | None = None, stop_loss_pct: float = 0.03,
                 allow_short: tuple[str, ...] = ("future",)):
        super().__init__(instruments)
        if fast >= slow:
            raise ValueError("fast must be shorter than slow")
        self.fast, self.slow = fast, slow
        self.qty = qty or {}
        self.stop_loss_pct = stop_loss_pct
        self.allow_short = {AssetClass(a) for a in allow_short}
        self._hist: dict[str, deque] = {i.symbol: deque(maxlen=slow + 1) for i in instruments}

    def _order(self, inst: Instrument, side: Side, qty: float, reason: str) -> Order:
        return Order(instrument=inst, side=side, qty=qty, strategy=self.name, reason=reason)

    def on_bar(self, instrument: Instrument, price: float, now: datetime,
               position: Position | None) -> list[Order]:
        h = self._hist[instrument.symbol]
        h.append(price)
        if len(h) < self.slow + 1:
            return []

        prices = list(h)
        fast_now = sum(prices[-self.fast:]) / self.fast
        slow_now = sum(prices[-self.slow:]) / self.slow
        fast_prev = sum(prices[-self.fast - 1:-1]) / self.fast
        slow_prev = sum(prices[-self.slow - 1:-1]) / self.slow
        crossed_up = fast_prev <= slow_prev and fast_now > slow_now
        crossed_down = fast_prev >= slow_prev and fast_now < slow_now

        cur = position.qty if position else 0.0
        size = self.qty.get(instrument.symbol, instrument.qty_step)

        # Stop-loss first
        if cur != 0 and position.avg_price > 0:
            move = (price - position.avg_price) / position.avg_price
            if (cur > 0 and move <= -self.stop_loss_pct) or (cur < 0 and move >= self.stop_loss_pct):
                side = Side.SELL if cur > 0 else Side.BUY
                return [self._order(instrument, side, abs(cur), f"stop-loss {move:+.2%}")]

        can_short = instrument.asset_class in self.allow_short
        if crossed_up:
            orders = []
            if cur < 0:
                orders.append(self._order(instrument, Side.BUY, abs(cur), "cover on bullish cross"))
            if cur <= 0:
                orders.append(self._order(instrument, Side.BUY, size, "bullish SMA cross"))
            return orders
        if crossed_down:
            orders = []
            if cur > 0:
                orders.append(self._order(instrument, Side.SELL, cur, "exit on bearish cross"))
            if cur >= 0 and can_short:
                orders.append(self._order(instrument, Side.SELL, size, "bearish SMA cross (short)"))
            return orders
        return []
