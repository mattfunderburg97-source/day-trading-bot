"""Risk manager: every order passes through here before it reaches a broker.

Hard stops:
- daily loss limit  -> halts new risk until the next trading day (ET)
- max drawdown      -> halts new risk until a human resets it
Orders that only reduce an existing position are always allowed, so the bot can get flat.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from .brokers.base import Broker
from .market_hours import ET, is_market_open
from .models import Order


@dataclass
class RiskLimits:
    max_order_notional: float = 10_000.0
    max_position_notional: float = 25_000.0
    max_open_positions: int = 10
    max_daily_loss_pct: float = 0.03
    max_drawdown_pct: float = 0.15


class RiskManager:
    def __init__(self, limits: RiskLimits):
        self.limits = limits
        self.day = None
        self.day_start_equity: float | None = None
        self.peak_equity: float | None = None
        self.halted_today = False
        self.halted_drawdown = False

    @property
    def halted(self) -> bool:
        return self.halted_today or self.halted_drawdown

    def update_equity(self, equity: float, now: datetime) -> list[str]:
        """Call once per tick. Returns event messages (e.g. halts) for the journal."""
        events = []
        today = now.astimezone(ET).date()
        if today != self.day:
            if self.halted_today:
                events.append("New trading day: daily-loss halt cleared")
            self.day, self.day_start_equity, self.halted_today = today, equity, False
        self.peak_equity = max(self.peak_equity or equity, equity)

        if not self.halted_today and equity <= self.day_start_equity * (1 - self.limits.max_daily_loss_pct):
            self.halted_today = True
            events.append(f"HALT: daily loss limit hit (equity {equity:,.2f}, "
                          f"day start {self.day_start_equity:,.2f})")
        if not self.halted_drawdown and equity <= self.peak_equity * (1 - self.limits.max_drawdown_pct):
            self.halted_drawdown = True
            events.append(f"HALT: max drawdown hit (equity {equity:,.2f}, peak {self.peak_equity:,.2f}). "
                          "Manual reset required.")
        return events

    def to_state(self) -> dict:
        return {"day": self.day.isoformat() if self.day else None, "day_start_equity": self.day_start_equity,
                "peak_equity": self.peak_equity, "halted_today": self.halted_today,
                "halted_drawdown": self.halted_drawdown}

    def load_state(self, s: dict) -> None:
        from datetime import date
        self.day = date.fromisoformat(s["day"]) if s.get("day") else None
        self.day_start_equity = s.get("day_start_equity")
        self.peak_equity = s.get("peak_equity")
        self.halted_today = bool(s.get("halted_today"))
        self.halted_drawdown = bool(s.get("halted_drawdown"))   # survives restarts on purpose

    def reset_drawdown_halt(self) -> None:
        self.halted_drawdown = False
        self.peak_equity = None

    @staticmethod
    def is_reducing(order: Order, broker: Broker) -> bool:
        pos = broker.position(order.instrument.symbol)
        if not pos or pos.qty == 0:
            return False
        return (pos.qty > 0) != (order.signed_qty > 0) and order.qty <= abs(pos.qty) + 1e-12

    def check(self, order: Order, broker: Broker, price: float, now: datetime) -> tuple[bool, str]:
        inst = order.instrument
        if not is_market_open(inst.asset_class, now):
            return False, f"{inst.asset_class.value} market is closed"
        if price is None or price <= 0:
            return False, "no valid price"

        reducing = self.is_reducing(order, broker)
        if reducing:
            return True, "reduces position"
        if self.halted:
            return False, "trading halted by risk limits (only position-reducing orders allowed)"

        notional = order.qty * price * inst.multiplier
        if notional > self.limits.max_order_notional:
            return False, f"order notional {notional:,.2f} > limit {self.limits.max_order_notional:,.2f}"

        pos = broker.position(inst.symbol)
        cur_qty = pos.qty if pos else 0.0
        new_notional = abs(cur_qty + order.signed_qty) * price * inst.multiplier
        if new_notional > self.limits.max_position_notional:
            return False, f"position notional {new_notional:,.2f} > limit {self.limits.max_position_notional:,.2f}"

        if cur_qty == 0 and len(broker.positions()) >= self.limits.max_open_positions:
            return False, f"already at max open positions ({self.limits.max_open_positions})"
        return True, "ok"
