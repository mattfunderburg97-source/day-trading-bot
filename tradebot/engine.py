"""Glue: run setups over bars and print trade cards. Shared by scan, run and backtest."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Sequence

from .indicators import resample
from .models import AssetClass, Bar, Decision, Signal
from .setups import opening_range_breakout, range_support_bounce, vwap_pullback
from .setups.chart import CHART_STRATEGIES

RULEBOOK_SETUPS = "ABC"
CRYPTO_CHART_HOLD_HOURS = 12.0   # chart-strategy crypto trades close after 12 h if nothing else hit
CRYPTO_HOURLY = "JK"             # crypto strategies that run on 1-hour bars (moves big enough to beat fees)
CRYPTO_HOURLY_HOLD_HOURS = 48.0


def enabled_setups(asset: AssetClass | None = None) -> str:
    """Setup letters to run. TRADEBOT_SETUPS=ABCEFGHI (or "all"); default: the rulebook's A-C,
    or everything under TRADEBOT_RISK_PROFILE=explore.

    Crypto only: TRADEBOT_CRYPTO_SETUPS (e.g. BCFIJ), when set, replaces that list for the
    crypto scanner, so losing crypto strategies can be switched off without touching stocks."""
    import os
    raw = ""
    if asset is AssetClass.CRYPTO:
        raw = os.environ.get("TRADEBOT_CRYPTO_SETUPS", "").strip().upper()
    raw = raw or os.environ.get("TRADEBOT_SETUPS", "").strip().upper()
    if not raw:
        raw = "ALL" if os.environ.get("TRADEBOT_RISK_PROFILE", "").strip().lower() == "explore" else RULEBOOK_SETUPS
    if raw == "ALL":
        return RULEBOOK_SETUPS + "".join(CHART_STRATEGIES)
    return "".join(ch for ch in raw if ch.isalpha())


def _chart(letters: str, bars, symbol, asset, hold_hours=None) -> list[tuple[str, Signal | None, str]]:
    out = []
    for letter, fn in CHART_STRATEGIES.items():
        if letter in letters:
            sig, why = fn(bars, symbol, asset, hold_hours=hold_hours)
            out.append((fn.__doc__.split(":")[0].strip() + ": " + fn.__name__, sig, why))
    return out


def scan_stock(symbol: str, m5: Sequence[Bar], spy: Sequence[Bar] | None = None,
               setups: str | None = None) -> list[tuple[str, Signal | None, str]]:
    setups = enabled_setups() if setups is None else setups
    out = []
    if "A" in setups:
        sig, why = opening_range_breakout(m5, symbol, spy_bars=spy)
        out.append(("A: ORB", sig, why))
    if "B" in setups:
        sig, why = vwap_pullback(m5, symbol, AssetClass.STOCK)
        out.append(("B: VWAP pullback", sig, why))
    out += _chart(setups, m5, symbol, AssetClass.STOCK)
    return out


def scan_crypto(symbol: str, m5: Sequence[Bar], m15: Sequence[Bar] | None = None,
                h1: Sequence[Bar] | None = None, setups: str | None = None) -> list[tuple[str, Signal | None, str]]:
    """Crypto: B on 5-minute bars, C on 1h/15m, chart strategies on 15-minute bars and J
    (ceiling target) on 1-hour bars: bigger moves per trade, so fees eat less of each one."""
    setups = enabled_setups(AssetClass.CRYPTO) if setups is None else setups
    m15 = m15 if m15 is not None else resample(m5, 15)
    h1 = h1 if h1 is not None else resample(m5, 60)
    out = []
    if "B" in setups:
        sig, why = vwap_pullback(m5, symbol, AssetClass.CRYPTO)
        out.append(("B: VWAP pullback", sig, why))
    if "C" in setups:
        sig, why = range_support_bounce(h1, m15, symbol)
        out.append(("C: Range bounce", sig, why))
    fast = "".join(x for x in setups if x not in CRYPTO_HOURLY)
    slow = "".join(x for x in setups if x in CRYPTO_HOURLY)
    out += _chart(fast, m15, symbol, AssetClass.CRYPTO, hold_hours=CRYPTO_CHART_HOLD_HOURS)
    out += _chart(slow, h1, symbol, AssetClass.CRYPTO, hold_hours=CRYPTO_HOURLY_HOLD_HOURS)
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
