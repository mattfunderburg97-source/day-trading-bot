"""Crypto autopilot tuning after the first 51 paper trades: E/H/G switched off by
TRADEBOT_CRYPTO_SETUPS, and the rulebook fee rule (2R after fees) back on for crypto in explore."""
from datetime import datetime, timezone

import pytest

from tradebot.config import RiskConfig
from tradebot.engine import enabled_setups, scan_crypto
from tradebot.models import AssetClass, Bar, Signal
from tradebot.risk import AccountState, RiskManager

UTC = timezone.utc
NOW = datetime(2026, 12, 9, 12, tzinfo=UTC)


def _state(asset):
    return AccountState("acct", asset, 3000.0, 3000.0, 3000.0, 3000.0)


# --- 1. crypto strategy switch -------------------------------------------------------
def test_crypto_setups_env_only_changes_crypto(monkeypatch):
    monkeypatch.setenv("TRADEBOT_RISK_PROFILE", "explore")
    monkeypatch.delenv("TRADEBOT_SETUPS", raising=False)
    monkeypatch.setenv("TRADEBOT_CRYPTO_SETUPS", "BCFIJ")
    assert enabled_setups(AssetClass.CRYPTO) == "BCFIJ"
    assert enabled_setups(AssetClass.STOCK) == "ABCEFGHIJ"     # stocks keep everything
    assert enabled_setups() == "ABCEFGHIJ"


def test_crypto_setups_unset_falls_back_to_the_shared_list(monkeypatch):
    monkeypatch.setenv("TRADEBOT_RISK_PROFILE", "explore")
    monkeypatch.delenv("TRADEBOT_SETUPS", raising=False)
    monkeypatch.delenv("TRADEBOT_CRYPTO_SETUPS", raising=False)
    assert enabled_setups(AssetClass.CRYPTO) == "ABCEFGHIJ"   # turn E/H/G back on = unset it


def test_scan_crypto_runs_only_the_enabled_strategies(monkeypatch):
    monkeypatch.setenv("TRADEBOT_RISK_PROFILE", "explore")
    monkeypatch.setenv("TRADEBOT_CRYPTO_SETUPS", "BCFIJ")
    t0 = datetime(2026, 12, 1, tzinfo=UTC)
    from datetime import timedelta
    bars = [Bar(t0 + timedelta(minutes=5 * i), 100 + (i % 7), 101 + (i % 7), 99 + (i % 7), 100 + (i % 5), 10.0)
            for i in range(600)]
    names = {name.split(":")[0] for name, _, _ in scan_crypto("SOL-USD", bars)}
    assert names == {"B", "C", "F", "I", "J"}
    assert not names & {"E", "G", "H"}


# --- 2. fee rule ------------------------------------------------------------------------
def test_explore_crypto_needs_2r_after_fees():
    # 2R gross on a 1% stop: after 0.25%/side fees it is about 1.0R net, so without widening it is blocked
    sig = Signal("SOL-USD", AssetClass.CRYPTO, "I: Donchian breakout", 100.0, 99.0, target2=102.0)
    rm = RiskManager(RiskConfig.explore(crypto_fee_rate=0.0025, widen_targets_for_fees=False))
    d = rm.evaluate(sig, _state(AssetClass.CRYPTO), NOW)
    assert not d.approved
    assert any("after fees reward:risk is 1.0" in r and "need 2" in r for r in d.reasons), d.reasons
    # a chart-level target (J) is never moved: too close is still blocked, far enough passes
    rm = RiskManager(RiskConfig.explore(crypto_fee_rate=0.0025))
    j = Signal("SOL-USD", AssetClass.CRYPTO, "J: ceiling target", 100.0, 99.0, target2=102.0)
    assert not rm.evaluate(j, _state(AssetClass.CRYPTO), NOW).approved
    d = rm.evaluate(Signal("SOL-USD", AssetClass.CRYPTO, "J: ceiling target", 100.0, 99.0, target2=103.6),
                    _state(AssetClass.CRYPTO), NOW)
    assert d.approved, d.reasons
    assert d.plan.signal.target2 == 103.6


def test_explore_widens_crypto_strategy_targets_to_2r_after_fees():
    rm = RiskManager(RiskConfig.explore(crypto_fee_rate=0.0025))
    for setup in ("B: VWAP pullback", "F: RSI reversion", "I: Donchian breakout"):
        d = rm.evaluate(Signal("SOL-USD", AssetClass.CRYPTO, setup, 100.0, 99.0, target2=102.0),
                        _state(AssetClass.CRYPTO), NOW)
        assert d.approved, d.reasons
        # fee 0.5 per unit round trip: 100 + 0.5 + 2 * (1 + 0.5) = 103.5
        assert d.plan.signal.target2 == pytest.approx(103.5)
        assert any("target widened from 102 to 103.5 (2R after fees)" in r for r in d.reasons), d.reasons
        t, e, st = d.plan.signal.target2, 100.0, 99.0
        assert (t - e - 0.5) / (e - st + 0.5) >= 2 - 1e-9
    # a target already past 2R after fees is left alone
    d = rm.evaluate(Signal("SOL-USD", AssetClass.CRYPTO, "F: RSI reversion", 100.0, 99.0, target2=105.0),
                    _state(AssetClass.CRYPTO), NOW)
    assert d.plan.signal.target2 == 105.0 and not any("widened" in r for r in d.reasons)


def test_manual_and_stock_targets_are_never_widened():
    rm = RiskManager(RiskConfig.explore(crypto_fee_rate=0.0025, stock_fee_rate=0.001))
    m = rm.evaluate(Signal("SOL-USD", AssetClass.CRYPTO, "M: manual", 100.0, 99.0, target2=102.0),
                    _state(AssetClass.CRYPTO), NOW)
    assert not m.approved and not any("widened" in r for r in m.reasons)
    s = rm.evaluate(Signal("AAPL", AssetClass.STOCK, "F: RSI reversion", 100.0, 99.0, target2=102.0),
                    _state(AssetClass.STOCK), datetime(2026, 12, 9, 16, tzinfo=UTC))
    assert s.approved, s.reasons
    assert s.plan.signal.target2 == 102.0


def test_explore_stocks_still_only_need_to_beat_fees():
    cfg = RiskConfig.explore(stock_fee_rate=0.001)
    assert cfg.min_net_reward_risk[AssetClass.STOCK] == 0.0
    assert cfg.min_net_reward_risk[AssetClass.CRYPTO] == 2.0
    rm = RiskManager(cfg)
    s = Signal("AAPL", AssetClass.STOCK, "J: ceiling target", 100.0, 99.0, target2=101.2)
    d = rm.evaluate(s, _state(AssetClass.STOCK), datetime(2026, 12, 9, 16, tzinfo=UTC))   # 11:00 ET
    assert not any("after fees" in r for r in d.reasons), d.reasons


def test_strict_profile_fee_rule_unchanged():
    cfg = RiskConfig()
    assert cfg.min_net_reward_risk is None          # strict: same as min_reward_risk (2R)


# --- 4. coin list + liquidity floor ----------------------------------------------------
def test_crypto_coins_come_from_env(monkeypatch):
    from tradebot.cli import CRYPTO_DEFAULT, crypto_coins
    monkeypatch.setenv("TRADEBOT_CRYPTO_COINS", "btc-usd, ETH-USD  SOL-USD")
    assert crypto_coins() == ["BTC-USD", "ETH-USD", "SOL-USD"]
    monkeypatch.delenv("TRADEBOT_CRYPTO_COINS")
    assert crypto_coins() == CRYPTO_DEFAULT


def test_liquidity_floor_skips_thin_pairs_and_logs_once():
    from tradebot.universe import Universe
    logs, calls = [], []

    def volumes():
        calls.append(1)
        return {"BTC-USD": 300e6, "PNUT-USD": 0.1e6, "TAO-USD": 4.8e6}
    u = Universe(["BTC-USD", "PNUT-USD", "TAO-USD", "NEW-USD"], "crypto", log=logs.append,
                 min_volume_usd=5e6, volumes=volumes)
    assert u.symbols(now=1000.0) == ["BTC-USD"]
    assert u.symbols(now=1060.0) == ["BTC-USD"]
    assert len(calls) == 1                                   # volumes cached for an hour
    assert len([m for m in logs if "liquidity floor" in m]) == 3   # logged once, not every loop
    assert any("PNUT-USD, 24h volume $0.1M < $5M" in m for m in logs)


def test_liquidity_floor_fails_open_and_is_off_for_stocks():
    from tradebot.universe import Universe

    def broken():
        raise OSError("offline")
    u = Universe(["BTC-USD"], "crypto", log=lambda m: None, min_volume_usd=5e6, volumes=broken)
    assert u.symbols(now=1000.0) == ["BTC-USD"]             # no volume data yet: keep scanning
    s = Universe(["SPY"], "stocks", min_volume_usd=5e6, volumes=broken)
    assert s.min_volume_usd == 0 and s.symbols(now=1000.0) == ["SPY"]
