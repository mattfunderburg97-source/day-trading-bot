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

# Setups that hold for days or weeks: no 2R partial, no final target, no end-of-day flatten.
# They still have a hard stop and obey the kill switch.
SWING_SETUPS = frozenset({"D: Daily trend", "S: RSI(2) pullback"})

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
    # Reward:risk required AFTER round-trip fees. None = same as min_reward_risk (strict rulebook).
    # A {AssetClass: value} dict sets it per market (a missing market = None).
    min_net_reward_risk: float | dict | None = None
    # If set, a stop tighter than this fraction of entry is moved down to it (and the target
    # rescaled to 2R), so fees don't swamp tiny stops. {AssetClass: pct}; None = off.
    stop_floor_pct: dict | None = None
    # Trailing stop (Freqtrade-style): once price is this many R above entry, trail the stop
    # this many R below the highest price seen. None = off (strict rulebook).
    trailing_start_r: float | None = None
    trailing_distance_r: float = 1.0
    # Push a strategy's final target out until it meets min_net_reward_risk after fees
    # (instead of blocking the trade). Chart-level targets (J) are never moved.
    widen_targets_for_fees: bool = False
    # Short selling (stocks only). Off everywhere except the SPY day-trader profile.
    allow_shorts: bool = False
    # Fixed-dollar limits (used instead of the % ones when set): risk per trade, stop for the
    # day once up this much ("goal hit"), stop for the day once down this much, position cap.
    risk_dollars: float | None = None
    daily_goal_dollars: float | None = None
    daily_loss_dollars: float | None = None
    max_position_dollars: float | None = None
    profile: str = "strict"

    @classmethod
    def spyday(cls, **overrides) -> "RiskConfig":
        """SPY day trader (paper): longs and shorts, $250 risk a trade (positions up to $200k), at most 3 trades a day,
        one position at a time, done for the day at +$500 or -$500. No partials, no trailing:
        one target and a time stop, chosen by the backtest (tradebot.research.daytrade)."""
        base = dict(
            profile="spyday",
            allow_shorts=True,
            risk_dollars=250.0,
            daily_goal_dollars=500.0,
            daily_loss_dollars=500.0,
            max_position_dollars=200_000.0,   # up to 2x the $100k paper account, so tight SPY stops can
                                              # still risk the full $250 (the stop caps the loss)
            max_position_pct={AssetClass.STOCK: 1e9, AssetClass.CRYPTO: 0.0},
            max_open_positions=1,
            max_trades_per_day=3,
            max_losses_per_day=3,
            daily_loss_limit=1.0,             # the dollar limit above is the one that bites
            weekly_loss_limit=0.05,
            max_drawdown=0.10,
            min_reward_risk=1.0,
            min_net_reward_risk=0.0,
            tilt_losses_in_row=999,
            stock_min_price=1.0,
            stock_max_price=1_000_000.0,
            stock_entry_start_et="09:45",
            stock_entry_end_et="15:30",
            stock_flatten_et="15:55",
            crypto_universe=frozenset({"NONE"}),
        )
        base.update(overrides)
        return cls(**base)

    @classmethod
    def manual(cls, **overrides) -> "RiskConfig":
        """Manual mode (paper, local simulator): the bot finds SPY/QQQ setups and alerts; Matthew
        takes or skips each one. Guardrails a human needs most: $100 risk a trade, done for the day
        at -$200, 3 trades a day, and a 30-minute break after 2 losses in a row."""
        base = dict(
            profile="manual",
            allow_shorts=True,
            risk_dollars=100.0,
            daily_loss_dollars=200.0,
            daily_goal_dollars=None,
            max_position_dollars=50_000.0,
            max_position_pct={AssetClass.STOCK: 1e9, AssetClass.CRYPTO: 0.0},
            max_open_positions=2,
            max_trades_per_day=3,
            max_losses_per_day=3,
            daily_loss_limit=1.0,
            weekly_loss_limit=1.0,
            max_drawdown=0.5,
            min_reward_risk=1.0,
            min_net_reward_risk=0.0,
            tilt_losses_in_row=2,
            tilt_cooldown_minutes=30,
            stock_min_price=1.0,
            stock_max_price=1_000_000.0,
            stock_entry_start_et="09:35",
            stock_entry_end_et="15:30",
            stock_flatten_et="15:55",
            crypto_universe=frozenset({"NONE"}),
        )
        base.update(overrides)
        return cls(**base)

    @classmethod
    def manual_from_env(cls) -> "RiskConfig":
        o = {}
        for env, key in (("MANUAL_RISK_DOLLARS", "risk_dollars"), ("MANUAL_DAILY_LOSS", "daily_loss_dollars"),
                         ("MANUAL_DAILY_GOAL", "daily_goal_dollars"), ("MANUAL_MAX_POSITION", "max_position_dollars")):
            if os.environ.get(env, "").strip():
                o[key] = float(os.environ[env])
        if os.environ.get("MANUAL_MAX_TRADES", "").strip():
            o["max_trades_per_day"] = int(os.environ["MANUAL_MAX_TRADES"])
        return cls.manual(**o)

    @classmethod
    def spyswing(cls, **overrides) -> "RiskConfig":
        """SPY RSI(2) swing (paper): long only, one position, bought and sold near the close
        (15:50-15:58 ET), held overnight for up to 10 days. $250 risk to the safety stop.
        No target: the strategy sells when SPY closes above its 5-day average."""
        base = dict(
            profile="spyswing",
            risk_dollars=250.0,
            max_position_dollars=100_000.0,   # no leverage overnight
            max_position_pct={AssetClass.STOCK: 1e9, AssetClass.CRYPTO: 0.0},
            max_open_positions=1,
            max_trades_per_day=1,
            max_losses_per_day=1,
            daily_loss_limit=1.0,
            weekly_loss_limit=1.0,
            max_drawdown=0.10,
            min_reward_risk=0.0,
            min_net_reward_risk=0.0,
            tilt_losses_in_row=999,
            stock_min_price=1.0,
            stock_max_price=1_000_000.0,
            stock_entry_start_et="15:50",
            stock_entry_end_et="15:58",
            crypto_universe=frozenset({"NONE"}),
        )
        base.update(overrides)
        return cls(**base)

    @classmethod
    def explore(cls, **overrides) -> "RiskConfig":
        """Paper-only 'get data on the board' profile: same sizing math, much looser gates.

        Still long-only, still a real stop below entry, still paper/sandbox only. What changes:
        more positions and trades per day, wider loss limits, any crypto/stock price, longer stock
        entry window, fee check only requires a stock target to clear fees (crypto keeps the
        rulebook's 2R after fees), tight stops widened to a
        floor, and a trailing stop.
        """
        base = dict(
            profile="explore",
            min_reward_risk=1.0,           # gross target at least 1R (strategy setups still aim for 2R)
            max_position_pct={AssetClass.STOCK: 0.10, AssetClass.CRYPTO: 0.10},
            max_open_positions=10,
            max_trades_per_day=40,
            max_losses_per_day=15,
            daily_loss_limit=0.05,
            weekly_loss_limit=0.15,
            max_drawdown=0.30,
            tilt_losses_in_row=999,
            stock_min_price=1.0,
            stock_max_price=1_000_000.0,
            stock_entry_start_et="09:35",
            stock_entry_end_et="15:45",
            crypto_universe=frozenset(),   # empty = any pair
            # crypto: the rulebook fee rule (target worth 2R after round-trip fees), because fees
            # were most of the crypto loss in the first 51 paper trades; stocks: target only has
            # to beat round-trip fees
            min_net_reward_risk={AssetClass.CRYPTO: 2.0, AssetClass.STOCK: 0.0},
            widen_targets_for_fees=True,   # crypto B/F/I: aim for 2R after fees instead of being blocked
            stop_floor_pct={AssetClass.CRYPTO: 0.006, AssetClass.STOCK: 0.0015},
            trailing_start_r=1.0,
            trailing_distance_r=1.0,
        )
        base.update(overrides)
        return cls(**base)


def risk_config_from_env() -> RiskConfig:
    """TRADEBOT_RISK_PROFILE=strict (rulebook v0.1, default) or explore (paper data collection).
    CRYPTO_FEE_RATE / STOCK_FEE_RATE override the per-side fee assumption in either profile."""
    overrides = {}
    if os.environ.get("CRYPTO_FEE_RATE", "").strip():
        overrides["crypto_fee_rate"] = float(os.environ["CRYPTO_FEE_RATE"])
    if os.environ.get("STOCK_FEE_RATE", "").strip():
        overrides["stock_fee_rate"] = float(os.environ["STOCK_FEE_RATE"])
    if os.environ.get("MIN_REWARD_RISK", "").strip():
        overrides["min_reward_risk"] = float(os.environ["MIN_REWARD_RISK"])
    profile = os.environ.get("TRADEBOT_RISK_PROFILE", "strict").strip().lower()
    if profile == "explore":
        return RiskConfig.explore(**overrides)
    if profile == "spyday":
        for env, key in (("SPYDAY_RISK_DOLLARS", "risk_dollars"), ("SPYDAY_DAILY_GOAL", "daily_goal_dollars"),
                         ("SPYDAY_DAILY_LOSS", "daily_loss_dollars"), ("SPYDAY_MAX_POSITION", "max_position_dollars")):
            if os.environ.get(env, "").strip():
                overrides[key] = float(os.environ[env])
        if os.environ.get("SPYDAY_MAX_TRADES", "").strip():
            overrides["max_trades_per_day"] = int(os.environ["SPYDAY_MAX_TRADES"])
        return RiskConfig.spyday(**overrides)
    if profile == "spyswing":
        for env, key in (("SPYSWING_RISK_DOLLARS", "risk_dollars"), ("SPYSWING_MAX_POSITION", "max_position_dollars")):
            if os.environ.get(env, "").strip():
                overrides[key] = float(os.environ[env])
        return RiskConfig.spyswing(**overrides)
    return RiskConfig(**overrides)


@dataclass(frozen=True)
class TrendRiskConfig:
    """Limits for Setup D, the daily trend sleeves (see docs/research/RESEARCH.md).

    These run on their own paper accounts ("trend-crypto", "trend-stock") so their
    week-long holds never use up the day-trading account's positions or limits.
    """
    universe: frozenset = frozenset({"BTC-USD", "ETH-USD", "SPY"})
    # A trend sleeve may put at most this share of its account in one symbol.
    max_position_pct: float = 1.0
    max_open_positions: int = 3
    # Wide disaster stop, as a fraction below entry. Trend exits normally come from the signal.
    disaster_stop_pct: dict = field(
        default_factory=lambda: {AssetClass.STOCK: 0.12, AssetClass.CRYPTO: 0.25}
    )
    daily_loss_limit: float = 0.06
    # Research: trend sleeves still drew down ~25-55% per symbol since 2019 (ETH worst), so this is a
    # circuit breaker for "something is broken", not a normal-weather limit. Reset: tradebot resume.
    max_drawdown: float = 0.40
    crypto_fee_rate: float = 0.005
    stock_fee_rate: float = 0.0
    # Only trade when the target weight moves by at least this much (avoids churn on tiny changes).
    min_trade_pct: float = 0.05


def load_dotenv(path: str | os.PathLike = ".env") -> None:
    """Minimal .env loader (no dependency). Existing env vars win."""
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def env_float(name: str, default: float) -> float:
    v = os.environ.get(name, "")
    return float(v) if v.strip() else default
