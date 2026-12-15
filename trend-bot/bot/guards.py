"""Protection against bad market data, the most common way a 24/7 bot hurts itself.

- Bad ticks: zero, negative, NaN or infinite prices are dropped.
- Spikes: a single-tick move larger than max_jump is held back until it is confirmed by
  `confirm_ticks` consecutive prices near the new level (a real crash confirms itself;
  a bad print does not).
- Staleness: if a symbol's price hasn't changed for max_stale_seconds while its market is
  open, the feed is probably frozen. The engine then stops opening new trades in it.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class _SymState:
    last_good: float | None = None
    last_change: datetime | None = None
    pending: list[float] = field(default_factory=list)


class PriceGuard:
    def __init__(self, max_jump: float = 0.20, confirm_ticks: int = 3, max_stale_seconds: float = 600):
        self.max_jump = max_jump
        self.confirm_ticks = confirm_ticks
        self.max_stale_seconds = max_stale_seconds
        self._s: dict[str, _SymState] = {}

    def check(self, symbol: str, price, now: datetime) -> tuple[float | None, str]:
        """Returns (usable price or None, reason). Reason is '' when the price is fine."""
        st = self._s.setdefault(symbol, _SymState())
        try:
            price = float(price)
        except (TypeError, ValueError):
            return None, f"unreadable price {price!r}"
        if not math.isfinite(price) or price <= 0:
            return None, f"invalid price {price}"

        if st.last_good is not None and abs(price / st.last_good - 1) > self.max_jump:
            st.pending.append(price)
            near = [p for p in st.pending if abs(p / price - 1) < 0.02]
            if len(near) < self.confirm_ticks:
                return None, (f"price jump {price / st.last_good - 1:+.1%} held for confirmation "
                              f"({len(near)}/{self.confirm_ticks})")
            # confirmed: accept the new level
        st.pending.clear()
        if price != st.last_good:
            st.last_change = now
        st.last_good = price
        return price, ""

    def is_stale(self, symbol: str, now: datetime) -> bool:
        st = self._s.get(symbol)
        if not st or st.last_change is None:
            return False
        return (now - st.last_change).total_seconds() > self.max_stale_seconds

    def mark_session_start(self, symbol: str, now: datetime) -> None:
        """Call when a market opens so the overnight pause doesn't count as stale."""
        st = self._s.get(symbol)
        if st:
            st.last_change = now
