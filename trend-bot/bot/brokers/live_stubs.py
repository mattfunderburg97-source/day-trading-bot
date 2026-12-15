"""Placeholders for live brokers. They refuse to trade until implemented and tested.

Before filling one in:
  1. Confirm the broker offers an official trading API for your account type and region,
     and which asset classes it covers there.
  2. Keep keys in environment variables (.env), never in config.yaml or git.
  3. Run it against the broker's paper/sandbox environment first, if it has one.
"""
from __future__ import annotations

from datetime import datetime

from ..models import Fill, Instrument, Order, Position
from .base import Broker


class _NotImplementedBroker(Broker):
    is_live = True
    notes = ""

    def __init__(self, **_kwargs):
        raise NotImplementedError(
            f"The {self.name} adapter is not built yet. {self.notes} "
            "Use broker: paper in config.yaml for now.")

    def submit(self, order: Order, price: float, now: datetime) -> list[Fill]: raise NotImplementedError
    def on_price(self, instrument: Instrument, price: float, now: datetime, market_open: bool = True) -> list[Fill]: raise NotImplementedError
    def cancel_all(self, symbol: str | None = None) -> int: raise NotImplementedError
    def position(self, symbol: str) -> Position | None: raise NotImplementedError
    def positions(self) -> list[Position]: raise NotImplementedError
    def equity(self) -> float: raise NotImplementedError
    def cash(self) -> float: raise NotImplementedError


class WebullBroker(_NotImplementedBroker):
    name = "webull"
    notes = "Needs Webull OpenAPI access (app key/secret) for stocks/options/futures."


class CoinbaseBroker(_NotImplementedBroker):
    name = "coinbase"
    notes = "Needs Coinbase Advanced Trade API keys for crypto."
