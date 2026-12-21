from datetime import datetime, timedelta, timezone

import pytest

from helpers import et
from tradebot.brokers import PaperBroker
from tradebot.config import RiskConfig, risk_config_from_env
from tradebot.gateway import OrderGateway
from tradebot.indicators import atr, bollinger, macd, rsi, sma
from tradebot.journal import Journal
from tradebot.models import AssetClass, Bar, Signal
from tradebot.risk import AccountState, RiskManager
from tradebot.setups.chart import CHART_STRATEGIES, donchian_breakout, ema_cross, rsi_reversion
from tradebot.universe import Universe, top_crypto

UTC = timezone.utc
T0 = datetime(2026, 12, 1, tzinfo=UTC)


def series(closes, vol=1000.0, minutes=15):
    out = []
    for i, c in enumerate(closes):
        o = closes[i - 1] if i else c
        out.append(Bar(T0 + timedelta(minutes=minutes * i), o, max(o, c) * 1.001, min(o, c) * 0.999, c, vol))
    return out


def state(asset=AssetClass.CRYPTO, equity=3000.0, **kw):
    base = dict(account="coinbase" if asset is AssetClass.CRYPTO else "webull", asset_class=asset, equity=equity,
                day_start_equity=equity, week_start_equity=equity, peak_equity=equity)
    base.update(kw)
    return AccountState(**base)


# --- indicators ------------------------------------------------------------------
def test_sma_rsi_atr_bollinger_macd_shapes():
    c = [100 + (i % 7) - 3 for i in range(80)]
    assert sma([1, 2, 3, 4], 2) == [None, 1.5, 2.5, 3.5]
    r = rsi(c, 14)
    assert r[13] is None and all(0 <= x <= 100 for x in r[14:])
    assert rsi(list(range(1, 40)), 14)[-1] == 100.0
    a = atr(series(c), 14)
    assert a[12] is None and a[13] > 0
    mid, up, lo = bollinger(c, 20)
    assert lo[-1] < mid[-1] < up[-1]
    line, sig = macd(c)
    assert line[-1] is not None and sig[-1] is not None


# --- strategies --------------------------------------------------------------------
def test_every_strategy_skips_with_too_few_bars():
    for fn in CHART_STRATEGIES.values():
        sig, why = fn(series([100.0] * 10), "BTC-USD", AssetClass.CRYPTO)
        assert sig is None and "need" in why


def test_ema_cross_fires_on_turn_up_above_trend():
    closes = [100 + i * 0.5 for i in range(60)] + [128 - i * 0.6 for i in range(12)]
    closes += [closes[-1] + 1.5 * (i + 1) for i in range(15)]
    hits = []
    for n in range(60, len(closes) + 1):
        sig, _ = ema_cross(series(closes[:n]), "BTC-USD", AssetClass.CRYPTO)
        if sig:
            hits.append(sig)
    assert hits, "expected a 9/21 cross up"
    s = hits[0]
    assert s.stop < s.entry and s.target2 == pytest.approx(s.entry + 2 * (s.entry - s.stop))


def test_rsi_reversion_fires_after_oversold():
    closes = [100.0] * 20 + [100 - 2 * i for i in range(1, 16)] + [72.0 + 3 * i for i in range(1, 8)]
    hits = [s for n in range(36, len(closes) + 1)
            if (s := rsi_reversion(series(closes[:n]), "ETH-USD", AssetClass.CRYPTO)[0])]
    assert len(hits) == 1
    assert "RSI back above 30" in hits[0].reason


def test_donchian_needs_fresh_breakout_and_volume():
    closes = [100.0 + (i % 3) * 0.1 for i in range(30)] + [105.0]
    bars = series(closes)
    sig, _ = donchian_breakout(bars, "SPY", AssetClass.STOCK)
    assert sig is not None and sig.entry == 105.0
    bars[-1] = Bar(bars[-1].ts, bars[-1].open, bars[-1].high, bars[-1].low, bars[-1].close, 10.0)
    sig, why = donchian_breakout(bars, "SPY", AssetClass.STOCK)
    assert sig is None and "volume" in why


# --- explore risk profile -------------------------------------------------------------
def test_explore_widens_tight_crypto_stop_and_passes_where_strict_blocks():
    sig = Signal("DOGE-USD", AssetClass.CRYPTO, "B: VWAP pullback", 0.40, 0.399, target2=0.402)
    strict = RiskManager(RiskConfig()).evaluate(sig, state(), et(10, 0))
    assert not strict.approved   # DOGE not in the rulebook universe and fees swamp the stop
    # with the crypto fee rule at 2R after fees, the 2R-gross target is pushed out until it qualifies
    wide = RiskManager(RiskConfig.explore()).evaluate(sig, state(), et(10, 0))
    assert wide.approved, wide.reasons
    assert any("target widened" in r for r in wide.reasons) and wide.plan.signal.target2 > 0.40 + 2 * 0.40 * 0.006
    # the stop widening itself, with the old "beat fees" crypto setting
    d = RiskManager(RiskConfig.explore(min_net_reward_risk={AssetClass.CRYPTO: 0.0})).evaluate(sig, state(), et(10, 0))
    assert d.approved, d.reasons
    assert d.plan.signal.stop == pytest.approx(0.40 * (1 - 0.006))
    assert d.plan.signal.target2 == pytest.approx(0.40 + 2 * 0.40 * 0.006)
    assert any("stop widened" in r for r in d.reasons)


def test_explore_allows_any_stock_price_and_more_positions():
    rm = RiskManager(RiskConfig.explore())
    sig = Signal("SPY", AssetClass.STOCK, "E: EMA cross", 726.0, 723.0, target2=732.0)
    d = rm.evaluate(sig, state(AssetClass.STOCK, 10_000, open_symbols=("A", "B", "C")), et(10, 0))
    assert d.approved, d.reasons
    assert d.plan.notional <= 1000.0 + 1e-6   # 10% position cap in explore


def test_explore_still_blocks_a_target_that_cannot_beat_fees():
    rm = RiskManager(RiskConfig.explore(stop_floor_pct=None))
    sig = Signal("BTC-USD", AssetClass.CRYPTO, "M: manual", 100.0, 99.9, target2=100.2)
    d = rm.evaluate(sig, state(), et(10, 0))
    assert not d.approved and any("after fees" in r for r in d.reasons)


def test_profile_from_env(monkeypatch):
    monkeypatch.setenv("TRADEBOT_RISK_PROFILE", "explore")
    monkeypatch.setenv("CRYPTO_FEE_RATE", "0.0025")
    cfg = risk_config_from_env()
    assert cfg.profile == "explore" and cfg.crypto_fee_rate == 0.0025
    monkeypatch.setenv("TRADEBOT_RISK_PROFILE", "strict")
    assert risk_config_from_env().profile == "strict"


# --- gateway: adjusted signal, trailing stop, target below 2R -----------------------------
def _gw(cfg):
    j = Journal(":memory:")
    return OrderGateway("coinbase", AssetClass.CRYPTO, PaperBroker("p", fee_rate=cfg.crypto_fee_rate), j, 3000.0,
                        RiskManager(cfg)), j


def test_trailing_stop_raises_and_never_lowers():
    gw, j = _gw(RiskConfig.explore(crypto_fee_rate=0.0, stop_floor_pct=None, trailing_start_r=1.0))
    t0 = datetime(2026, 12, 9, 12, tzinfo=UTC)
    d = gw.submit(Signal("ETH-USD", AssetClass.CRYPTO, "E: EMA cross", 100.0, 98.0, target2=104.0), t0)
    assert d.approved, d.reasons
    tid = j.open_trades("coinbase")[0]["id"]
    gw.on_bar("ETH-USD", Bar(t0, 100, 102.5, 100, 102, 1), t0 + timedelta(minutes=5))   # +1.25R high
    assert j.get(tid)["stop"] == pytest.approx(100.5)
    gw.on_bar("ETH-USD", Bar(t0, 102, 102.2, 101, 101.5, 1), t0 + timedelta(minutes=10))  # lower high
    assert j.get(tid)["stop"] == pytest.approx(100.5)


def test_gateway_journals_the_widened_stop():
    gw, j = _gw(RiskConfig.explore(min_net_reward_risk={AssetClass.CRYPTO: 0.0}))
    d = gw.submit(Signal("SOL-USD", AssetClass.CRYPTO, "B: VWAP pullback", 100.0, 99.9, target2=100.3),
                  datetime(2026, 12, 9, 12, tzinfo=UTC))
    assert d.approved, d.reasons
    assert j.open_trades("coinbase")[0]["stop"] == pytest.approx(99.4)


def test_final_target_below_2r_closes_the_whole_trade():
    gw, j = _gw(RiskConfig.explore(crypto_fee_rate=0.0, stop_floor_pct=None, trailing_start_r=None,
                                    min_net_reward_risk={AssetClass.CRYPTO: 0.0}))
    t0 = datetime(2026, 12, 9, 12, tzinfo=UTC)
    gw.submit(Signal("BTC-USD", AssetClass.CRYPTO, "M: manual", 100.0, 99.0, target2=101.5), t0)
    out = gw.on_bar("BTC-USD", Bar(t0, 100, 101.6, 100, 101.2, 1), t0 + timedelta(minutes=5))
    assert any("final target" in o for o in out)
    assert not j.open_trades("coinbase")


# --- dynamic universe ---------------------------------------------------------------
def test_top_crypto_ranks_by_volume_and_skips_stablecoins():
    products = {"products": [
        {"product_id": "BTC-USD", "base_currency_id": "BTC", "quote_currency_id": "USD", "status": "online",
         "approximate_quote_24h_volume": "900"},
        {"product_id": "USDT-USD", "base_currency_id": "USDT", "quote_currency_id": "USD", "status": "online",
         "approximate_quote_24h_volume": "800"},
        {"product_id": "DOGE-USD", "base_currency_id": "DOGE", "quote_currency_id": "USD", "status": "online",
         "approximate_quote_24h_volume": "50"},
        {"product_id": "ETH-EUR", "base_currency_id": "ETH", "quote_currency_id": "EUR", "status": "online",
         "approximate_quote_24h_volume": "999"},
        {"product_id": "OLD-USD", "base_currency_id": "OLD", "quote_currency_id": "USD", "status": "delisted",
         "approximate_quote_24h_volume": "999"},
    ]}
    assert top_crypto(5, fetch=lambda url: products) == ["BTC-USD", "DOGE-USD"]


def test_universe_mixes_fixed_and_dynamic_and_keeps_last_good_list():
    calls = []

    def top(n):
        calls.append(n)
        if len(calls) > 1:
            raise RuntimeError("api down")
        return ["BTC-USD", "XRP-USD"]

    u = Universe(["btc-usd", "top2"], "crypto", log=lambda m: None, top=top)
    assert u.symbols(now=1000.0) == ["BTC-USD", "XRP-USD"]
    assert u.symbols(now=1000.0 + 4000) == ["BTC-USD", "XRP-USD"]   # refresh failed: keep last list
    assert calls == [2, 2]
