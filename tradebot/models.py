from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum


class AssetClass(str, Enum):
    STOCK = "stock"
    CRYPTO = "crypto"


@dataclass(frozen=True)
class Bar:
    ts: datetime  # bar OPEN time, timezone-aware UTC
    open: float
    high: float
    low: float
    close: float
    volume: float

    @property
    def green(self) -> bool:
        return self.close > self.open


@dataclass
class Signal:
    """A trade idea produced by a setup (or typed in by a human).

    side "BUY" = long (stop below entry), "SELL" = short (stop above entry). Shorts are only
    accepted by a risk profile with allow_shorts (the SPY day trader), stocks only."""

    symbol: str
    asset_class: AssetClass
    setup: str
    entry: float
    stop: float
    target2: float | None = None
    ts: datetime | None = None
    reason: str = ""
    time_stop_hours: float | None = None
    exit_by_et: str | None = None  # "HH:MM" ET hard exit for stock setups
    side: str = "BUY"
    # Swing sleeves (Setup D) size by dollars of exposure, not by the stop distance.
    target_notional: float | None = None
    # True: one exit at target2, no half-off at 2R (the SPY day trader's tested exit)
    single_target: bool = False

    @property
    def direction(self) -> int:
        return -1 if self.side == "SELL" else 1

    @property
    def risk_per_unit(self) -> float:
        return abs(self.entry - self.stop)

    @property
    def target1(self) -> float:
        """First target is always 2R (rulebook: half off at 2R), in the trade's direction."""
        return self.entry + self.direction * 2 * self.risk_per_unit


@dataclass
class OrderPlan:
    signal: Signal
    quantity: float
    risk_dollars: float
    notional: float
    est_fees: float = 0.0
    notes: list[str] = field(default_factory=list)


@dataclass
class Decision:
    approved: bool
    reasons: list[str]
    plan: OrderPlan | None = None

    def __str__(self) -> str:
        head = "PASS" if self.approved else "BLOCK"
        return f"{head}: " + "; ".join(self.reasons)


@dataclass
class Fill:
    symbol: str
    side: str
    quantity: float
    price: float
    fee: float = 0.0
    order_id: str = ""
    status: str = "filled"  # filled | submitted (async broker) | simulated
