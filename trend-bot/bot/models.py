"""Core data types shared by every part of the bot."""
from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum


class AssetClass(str, Enum):
    CRYPTO = "crypto"
    STOCK = "stock"
    OPTION = "option"
    FUTURE = "future"


class Side(str, Enum):
    BUY = "buy"
    SELL = "sell"


class OrderType(str, Enum):
    MARKET = "market"
    LIMIT = "limit"
    STOP = "stop"


class OrderStatus(str, Enum):
    PENDING = "pending"
    FILLED = "filled"
    REJECTED = "rejected"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class Instrument:
    symbol: str
    asset_class: AssetClass
    # Contract multiplier: 1 for stock/crypto, 100 for equity options, e.g. 5 for MES futures.
    multiplier: float = 1.0
    # Smallest tradeable quantity step (crypto can be fractional).
    qty_step: float = 1.0
    # Futures only: cash held as margin per contract.
    margin_per_contract: float = 0.0

    @property
    def is_margined(self) -> bool:
        return self.asset_class == AssetClass.FUTURE


_order_ids = itertools.count(1)


@dataclass
class Order:
    instrument: Instrument
    side: Side
    qty: float
    order_type: OrderType = OrderType.MARKET
    limit_price: float | None = None
    stop_price: float | None = None
    strategy: str = "manual"
    reason: str = ""
    id: int = field(default_factory=lambda: next(_order_ids))
    status: OrderStatus = OrderStatus.PENDING
    created_at: datetime | None = None
    reject_reason: str = ""

    @property
    def signed_qty(self) -> float:
        return self.qty if self.side == Side.BUY else -self.qty


@dataclass
class Fill:
    order_id: int
    instrument: Instrument
    side: Side
    qty: float
    price: float
    commission: float
    time: datetime
    strategy: str
    realized_pnl: float = 0.0


@dataclass
class Position:
    instrument: Instrument
    qty: float = 0.0          # positive = long, negative = short
    avg_price: float = 0.0
    realized_pnl: float = 0.0

    def market_value(self, price: float) -> float:
        return self.qty * price * self.instrument.multiplier

    def unrealized_pnl(self, price: float) -> float:
        return (price - self.avg_price) * self.qty * self.instrument.multiplier
