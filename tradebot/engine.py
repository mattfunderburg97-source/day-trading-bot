"""Glue: run setups over bars and print trade cards. Shared by scan, run and backtest."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Sequence

from .indicators import resample
from .models import AssetClass, Bar, Decision, Signal
from .setups import opening_range_breakout, range_support_bounce, vwap_pullback


def scan_stock(symbol: str, m5: Sequence[Bar], spy: Sequence[Bar] | None = None) -> list[tuple[str, Signal | None, str]]:
    out = []
    sig, why = opening_range_breakout(m5, symbol, spy_bars=spy)
    out.append(("A: ORB", sig, why))
    sig, why = vwap_pullback(m5, symbol, AssetClass.STOCK)
    out.append(("B: VWAP pullback", sig, why))
    return out


def scan_crypto(symbol: str, m5: Sequence[Bar], m15: Sequence[Bar] | None = None,
                h1: Sequence[Bar] | None = None) -> list[tuple[str, Signal | None, str]]:
    m15 = m15 if m15 is not None else resample(m5, 15)
    h1 = h1 if h1 is not None else resample(m5, 60)
    out = []
    sig, why = vwap_pullback(m5, symbol, AssetClass.CRYPTO)
    out.append(("B: VWAP pullback", sig, why))
    sig, why = range_support_bounce(h1, m15, symbol)
    out.append(("C: Range bounce", sig, why))
    return out


def trade_card(sig: Signal, d: Decision) -> str:
    lines = [
        f"┌ {sig.symbol}  {sig.setup}  ({sig.asset_class.value})",
        f"│ entry {sig.entry:g}   stop {sig.stop:g}   2R {sig.target1:.6g}   final {sig.target2 if sig.target2 else sig.target1:.6g}",
        f"│ why: {sig.reason}",
    ]
    if d.plan:
        p = d.plan
        lines.append(f"│ size {p.quantity:g} (${p.notional:,.2f})   risk ${p.risk_dollars:.2f}   est fees ${p.est_fees:.2f}")
    lines.append(f"└ {d}")
    return "\n".join(lines)


def bar_close(bar: Bar, minutes: int = 5) -> datetime:
    return bar.ts + timedelta(minutes=minutes)
