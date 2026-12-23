from __future__ import annotations

import itertools

from ..models import Fill, OrderPlan


class PaperBroker:
    """Local simulated broker. Fills limit entries at the limit price, exits at the given price."""

    mode = "paper"

    def __init__(self, name: str = "paper", fee_rate: float = 0.0, slippage: float = 0.0):
        self.name = name
        self.fee_rate = fee_rate
        self.slippage = slippage
        self._ids = itertools.count(1)
        self.stops: dict[str, float] = {}

    @property
    def is_paper(self) -> bool:
        return True

    def place_entry(self, plan: OrderPlan) -> Fill:
        d = plan.signal.direction
        px = plan.signal.entry * (1 + d * self.slippage)
        self.stops[plan.signal.symbol] = plan.signal.stop
        return Fill(plan.signal.symbol, plan.signal.side, plan.quantity, px, px * plan.quantity * self.fee_rate,
                    f"{self.name}-{next(self._ids)}", "simulated")

    def update_stop(self, symbol: str, qty: float, stop: float, side: str = "SELL") -> None:
        self.stops[symbol] = stop

    def place_exit(self, symbol: str, qty: float, price: float, reason: str, side: str = "SELL") -> Fill:
        px = price * (1 + self.slippage) if side == "BUY" else price * (1 - self.slippage)
        if qty <= 0:
            raise ValueError("exit qty must be positive")
        return Fill(symbol, side, qty, px, px * qty * self.fee_rate, f"{self.name}-{next(self._ids)}", "simulated")
