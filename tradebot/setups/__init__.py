"""The three rulebook v0.1 setups. Anything else is a skip.

Each setup looks at bars ending with the last CLOSED bar and returns
(Signal | None, why). `why` explains a skip so the scanner can show its work.
"""
from .orb import opening_range_breakout
from .range_bounce import range_support_bounce
from .vwap_pullback import vwap_pullback

__all__ = ["opening_range_breakout", "vwap_pullback", "range_support_bounce"]
