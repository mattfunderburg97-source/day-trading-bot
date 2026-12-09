"""Rulebook v0.1 defaults, in one place.

Changing a number here is a rulebook change: do it on the weekend, with journal
data behind it, never mid-session.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from .models import AssetClass

# Hard switch. v0.1 of the bot never sends live orders. The gateway refuses any
# broker that is not paper/sandbox/dry-run while this is False. Flipping it is
# not enough on its own: no live adapter exists in this version.
LIVE_TRADING_ENABLED = False

CRYPTO_UNIVERSE = {"BTC-USD", "ETH-USD", "SOL-USD", "BTC-USDC", "ETH-USDC", "SOL-USDC"}


@dataclass(frozen=True)
class RiskConfig:
    risk_per_trade: float = 0.005  # 0.5% of account
    max_position_pct: dict = field(
        default_factory=lambda: {AssetClass.STOCK: 0.25, AssetClass.CRYPTO: 0.20}
    )
    max_open_positions: int = 2
    daily_loss_limit: float = 0.015  # 1.5% of start-of-day equity
    max_losses_per_day: int = 3
    max_trades_per_day: int = 4
    weekly_loss_limit: float = 0.04
    max_drawdown: float = 0.10  # from peak -> paper only
    min_reward_risk: float = 2.0
    min_stop_distance_pct: float = 0.0005  # sanity: stop must be meaningfully below entry
    tilt_losses_in_row: int = 2
    tilt_cooldown_minutes: int = 15
    crypto_fee_rate: float = 0.005  # per side; Coinbase intro maker fee. Check your tier.
    stock_fee_rate: float = 0.0
    stock_min_price: float = 10.0
    stock_max_price: float = 300.0
    stock_entry_start_et: str = "09:45"
    stock_entry_end_et: str = "15:30"
    stock_flatten_et: str = "15:55"
    crypto_universe: frozenset = frozenset(CRYPTO_UNIVERSE)
    # Optional crypto session window in ET ("HH:MM", "HH:MM"); None = any time.
    crypto_window_et: tuple | None = None


def load_dotenv(path: str | os.PathLike = ".env") -> None:
    """Minimal .env loader (no dependency). Existing env vars win."""
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def env_float(name: str, default: float) -> float:
    v = os.environ.get(name, "")
    return float(v) if v.strip() else default
