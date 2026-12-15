"""The interface every broker (paper or live) must implement.

The engine only talks to this interface, so swapping paper -> Webull/Coinbase/etc.
is a config change, not a rewrite.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime

from ..models import Fill, Instrument, Order, Position


class Broker(ABC):
    name: str = "base"
    is_live: bool = False

    @abstractmethod
    def submit(self, order: Order, price: float, now: datetime) -> list[Fill]:
        """Send an order. Returns any immediate fills. Sets order.status / reject_reason."""

    @abstractmethod
    def on_price(self, instrument: Instrument, price: float, now: datetime,
                 market_open: bool = True) -> list[Fill]:
        """Feed the latest price; returns fills of resting limit/stop orders."""

    @abstractmethod
    def cancel_all(self, symbol: str | None = None) -> int:
        """Cancel resting orders. Returns how many were cancelled."""

    @abstractmethod
    def position(self, symbol: str) -> Position | None: ...

    @abstractmethod
    def positions(self) -> list[Position]: ...

    @abstractmethod
    def equity(self) -> float: ...

    @abstractmethod
    def cash(self) -> float: ...

    def last_price(self, symbol: str) -> float | None:
        return None
