from __future__ import annotations

from typing import Protocol, runtime_checkable

from ..models import Fill, OrderPlan


class BrokerSafetyError(RuntimeError):
    """Raised when an adapter is asked to do something v0.1 never allows (live orders, bad endpoint)."""


class OrderRejected(RuntimeError):
    """The broker refused an entry order (e.g. Alpaca's wash-trade check). Nothing was bought."""


@runtime_checkable
class Broker(Protocol):
    name: str
    mode: str  # "paper" | "sandbox" | "dry-run"

    @property
    def is_paper(self) -> bool: ...

    def place_entry(self, plan: OrderPlan) -> Fill: ...

    def update_stop(self, symbol: str, qty: float, stop: float) -> None: ...

    def place_exit(self, symbol: str, qty: float, price: float, reason: str) -> Fill: ...
