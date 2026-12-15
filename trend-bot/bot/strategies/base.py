from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime

from ..models import Instrument, Order, Position


class Strategy(ABC):
    """A strategy sees one price per instrument per tick and returns orders (or nothing)."""

    name = "base"

    def __init__(self, instruments: list[Instrument], **params):
        self.instruments = instruments
        self.params = params

    @abstractmethod
    def on_bar(self, instrument: Instrument, price: float, now: datetime,
               position: Position | None) -> list[Order]: ...
