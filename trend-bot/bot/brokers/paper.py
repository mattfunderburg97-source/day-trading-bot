"""Paper broker: simulates fills, slippage, commissions, cash and positions for all asset classes.

Accounting rules
- Crypto / stocks / options: fully cash-settled. Buying spends qty*price*multiplier.
- Futures: margined. Only realized P&L and commissions touch cash; margin is reserved
  against equity, and open P&L counts toward equity.
"""
from __future__ import annotations

import math
from datetime import datetime

from ..models import AssetClass, Fill, Instrument, Order, OrderStatus, OrderType, Position, Side
from .base import Broker

DEFAULT_COMMISSIONS = {
    # (per-unit fee, percent-of-notional fee)
    AssetClass.CRYPTO: (0.0, 0.006),   # ~0.6% taker, typical retail crypto exchange tier
    AssetClass.STOCK: (0.0, 0.0),
    AssetClass.OPTION: (0.65, 0.0),    # per contract
    AssetClass.FUTURE: (2.25, 0.0),    # per contract, all-in estimate
}


class PaperBroker(Broker):
    name = "paper"
    is_live = False

    def __init__(self, starting_cash: float = 100_000.0, slippage_bps: float = 5.0,
                 commissions: dict | None = None, allow_short: set[AssetClass] | None = None):
        if starting_cash <= 0:
            raise ValueError("starting_cash must be positive")
        self._cash = float(starting_cash)
        self.slippage = slippage_bps / 10_000
        self.commissions = {**DEFAULT_COMMISSIONS, **(commissions or {})}
        self.allow_short = allow_short if allow_short is not None else {AssetClass.FUTURE}
        self._positions: dict[str, Position] = {}
        self._prices: dict[str, float] = {}
        self._resting: list[Order] = []

    # ---------- queries ----------
    def position(self, symbol: str) -> Position | None:
        return self._positions.get(symbol)

    def positions(self) -> list[Position]:
        return [p for p in self._positions.values() if p.qty != 0]

    def cash(self) -> float:
        return self._cash

    def last_price(self, symbol: str) -> float | None:
        return self._prices.get(symbol)

    def equity(self) -> float:
        eq = self._cash
        for p in self._positions.values():
            if p.qty == 0:
                continue
            px = self._prices.get(p.instrument.symbol, p.avg_price)
            eq += p.unrealized_pnl(px) if p.instrument.is_margined else p.market_value(px)
        return eq

    def margin_used(self, exclude: str | None = None) -> float:
        return sum(abs(p.qty) * p.instrument.margin_per_contract
                   for s, p in self._positions.items()
                   if p.instrument.is_margined and s != exclude)

    def open_orders(self) -> list[Order]:
        return list(self._resting)

    # ---------- persistence ----------
    def to_state(self) -> dict:
        """Cash, positions and last prices. Resting orders are cancelled on restart on purpose:
        a stale limit order silently filling after a crash is worse than re-placing it."""
        return {"cash": self._cash, "prices": dict(self._prices),
                "positions": {s: {"qty": p.qty, "avg_price": p.avg_price, "realized_pnl": p.realized_pnl}
                              for s, p in self._positions.items() if p.qty != 0 or p.realized_pnl}}

    def load_state(self, state: dict, instruments: dict[str, Instrument]) -> list[str]:
        """Restore saved state. Returns warnings (e.g. positions in symbols no longer configured)."""
        warnings = []
        self._cash = float(state["cash"])
        self._prices.update({k: float(v) for k, v in state.get("prices", {}).items()})
        self._positions = {}
        for sym, p in state.get("positions", {}).items():
            inst = instruments.get(sym)
            if inst is None:
                warnings.append(f"saved position in {sym} ignored: symbol not in config (qty {p['qty']})")
                continue
            self._positions[sym] = Position(inst, float(p["qty"]), float(p["avg_price"]), float(p["realized_pnl"]))
        return warnings

    # ---------- orders ----------
    def submit(self, order: Order, price: float, now: datetime) -> list[Fill]:
        order.created_at = order.created_at or now
        self._prices[order.instrument.symbol] = price

        problem = self._validate(order)
        if problem:
            return self._reject(order, problem)

        if order.order_type == OrderType.MARKET:
            fill = self._try_fill(order, price, now)
            return [fill] if fill else []

        self._resting.append(order)
        # A limit/stop that is already marketable fills right away.
        return self.on_price(order.instrument, price, now)

    def on_price(self, instrument: Instrument, price: float, now: datetime,
                 market_open: bool = True) -> list[Fill]:
        if not math.isfinite(price) or price <= 0:
            return []
        self._prices[instrument.symbol] = price
        if not market_open:
            return []
        fills: list[Fill] = []
        for order in list(self._resting):
            if order.instrument.symbol != instrument.symbol:
                continue
            if self._triggered(order, price):
                self._resting.remove(order)
                # Limit orders fill at the limit or better; stops become market orders.
                ref = price
                if order.order_type == OrderType.LIMIT:
                    ref = min(price, order.limit_price) if order.side == Side.BUY else max(price, order.limit_price)
                fill = self._try_fill(order, ref, now, apply_slippage=order.order_type != OrderType.LIMIT)
                if fill:
                    fills.append(fill)
        return fills

    def cancel_all(self, symbol: str | None = None) -> int:
        keep, n = [], 0
        for o in self._resting:
            if symbol is None or o.instrument.symbol == symbol:
                o.status = OrderStatus.CANCELLED
                n += 1
            else:
                keep.append(o)
        self._resting = keep
        return n

    # ---------- internals ----------
    @staticmethod
    def _triggered(order: Order, price: float) -> bool:
        if order.order_type == OrderType.LIMIT:
            return price <= order.limit_price if order.side == Side.BUY else price >= order.limit_price
        if order.order_type == OrderType.STOP:
            return price >= order.stop_price if order.side == Side.BUY else price <= order.stop_price
        return True

    def _validate(self, order: Order) -> str:
        if not (order.qty > 0 and math.isfinite(order.qty)):
            return "quantity must be positive"
        step = order.instrument.qty_step
        if step > 0 and abs(round(order.qty / step) * step - order.qty) > 1e-9:
            return f"quantity {order.qty} is not a multiple of step {step}"
        if order.order_type == OrderType.LIMIT and not (order.limit_price and order.limit_price > 0):
            return "limit order needs a positive limit_price"
        if order.order_type == OrderType.STOP and not (order.stop_price and order.stop_price > 0):
            return "stop order needs a positive stop_price"
        return ""

    def _reject(self, order: Order, reason: str) -> list[Fill]:
        order.status = OrderStatus.REJECTED
        order.reject_reason = reason
        return []

    def _commission(self, inst: Instrument, qty: float, price: float) -> float:
        per_unit, pct = self.commissions.get(inst.asset_class, (0.0, 0.0))
        return per_unit * qty + pct * qty * price * inst.multiplier

    def _try_fill(self, order: Order, price: float, now: datetime,
                  apply_slippage: bool = True) -> Fill | None:
        inst = order.instrument
        slip = self.slippage if apply_slippage else 0.0
        fill_px = price * (1 + slip) if order.side == Side.BUY else price * (1 - slip)
        commission = self._commission(inst, order.qty, fill_px)

        pos = self._positions.get(inst.symbol) or Position(inst)
        new_qty = pos.qty + order.signed_qty
        if abs(new_qty) < 1e-12:
            new_qty = 0.0

        # Shorting rules
        if new_qty < 0 and inst.asset_class not in self.allow_short:
            self._reject(order, f"short selling {inst.asset_class.value} is disabled")
            return None

        # Buying power
        if inst.is_margined:
            needed = self.margin_used(exclude=inst.symbol) + abs(new_qty) * inst.margin_per_contract
            if abs(new_qty) > abs(pos.qty) and self.equity() - commission < needed:
                self._reject(order, f"insufficient margin (need {needed:,.2f})")
                return None
        elif order.side == Side.BUY:
            cost = order.qty * fill_px * inst.multiplier + commission
            if cost > self._cash + 1e-9:
                self._reject(order, f"insufficient cash (need {cost:,.2f}, have {self._cash:,.2f})")
                return None

        # Position + realized P&L
        realized = 0.0
        if pos.qty == 0 or (pos.qty > 0) == (order.signed_qty > 0):
            total = pos.qty + order.signed_qty
            pos.avg_price = (pos.qty * pos.avg_price + order.signed_qty * fill_px) / total
        else:
            closing = min(abs(order.signed_qty), abs(pos.qty))
            direction = 1 if pos.qty > 0 else -1
            realized = (fill_px - pos.avg_price) * closing * direction * inst.multiplier
            if new_qty == 0:
                pos.avg_price = 0.0
            elif (new_qty > 0) != (pos.qty > 0):   # flipped through zero
                pos.avg_price = fill_px
        pos.qty = new_qty
        pos.realized_pnl += realized
        self._positions[inst.symbol] = pos

        # Cash
        if inst.is_margined:
            self._cash += realized
        else:
            self._cash -= order.signed_qty * fill_px * inst.multiplier
        self._cash -= commission

        order.status = OrderStatus.FILLED
        return Fill(order_id=order.id, instrument=inst, side=order.side, qty=order.qty,
                    price=fill_px, commission=commission, time=now,
                    strategy=order.strategy, realized_pnl=realized)
