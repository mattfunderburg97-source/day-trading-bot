from datetime import timedelta

import pytest

from helpers import et
from tradebot.models import AssetClass, Signal
from tradebot.risk import AccountState, RiskManager

RM = RiskManager()


def state(asset=AssetClass.STOCK, equity=10_000.0, **kw):
    base = dict(account="webull" if asset is AssetClass.STOCK else "coinbase", asset_class=asset, equity=equity,
                day_start_equity=equity, week_start_equity=equity, peak_equity=equity)
    base.update(kw)
    return AccountState(**base)


def stock(entry=40.0, stop=39.6, **kw):
    return Signal("AAPL", AssetClass.STOCK, "A: ORB", entry, stop, **kw)


NOW = et(10, 0)


# --- sizing matches the rulebook's worked examples --------------------------
def test_stock_tight_stop_is_capped_at_25pct():
    p = RM.size(stock(40.0, 39.6), 10_000)
    assert p.quantity == 62  # 125 raw, capped to $2,500
    assert p.risk_dollars == pytest.approx(24.80)


def test_stock_wide_stop_sized_from_risk():
    p = RM.size(stock(40.0, 39.0), 10_000)
    assert p.quantity == 50 and p.risk_dollars == pytest.approx(50.0)


def test_crypto_fee_aware_and_capped_at_20pct():
    sig = Signal("BTC-USD", AssetClass.CRYPTO, "C: Range bounce", 90_000.0, 89_100.0)
    p = RM.size(sig, 3_000)
    assert p.quantity == pytest.approx(0.006666, abs=1e-6)
    assert p.notional <= 600


# --- PASS / BLOCK -------------------------------------------------------------
def test_clean_trade_passes():
    d = RM.evaluate(stock(), state(), NOW)
    assert d.approved, d.reasons


@pytest.mark.parametrize(
    "sig,st,now,needle",
    [
        (stock(stop=40.5), state(), NOW, "no valid stop"),
        (stock(stop=0), state(), NOW, "no valid stop"),
        (stock(entry=5.0, stop=4.9), state(), NOW, "universe"),
        (stock(target2=40.5), state(), NOW, "2R"),
        (stock(), state(), et(9, 40), "stock entries only"),
        (stock(), state(), et(15, 45), "stock entries only"),
        (stock(), state(), et(10, 0, day=12), "weekend"),
        (stock(exit_by_et="11:30"), state(), et(11, 31), "window ends"),
        (stock(), state(trades_today=4), NOW, "trades today"),
        (stock(), state(losses_today=3), NOW, "losing trades"),
        (stock(), state(equity=9_849.0, day_start_equity=10_000.0), NOW, "daily loss"),
        (stock(), state(equity=9_590.0, week_start_equity=10_000.0, peak_equity=10_000.0), NOW, "weekly loss"),
        (stock(), state(open_symbols=("X", "Y")), NOW, "positions open"),
        (stock(), state(open_symbols=("AAPL",)), NOW, "already in"),
        (stock(), state(killed_reason="manual"), NOW, "kill switch"),
        (stock(), state(consecutive_losses=2, last_loss_at=NOW - timedelta(minutes=5)), NOW, "tilt"),
        (Signal("DOGE-USD", AssetClass.CRYPTO, "B", 1.0, 0.9), state(AssetClass.CRYPTO, 3000), NOW, "universe"),
        (Signal("BTC-USD", AssetClass.CRYPTO, "B", 100, 99), state(), NOW, "sent to webull"),
        (stock(side="SELL"), state(), NOW, "long-only"),
    ],
)
def test_blocks(sig, st, now, needle):
    d = RM.evaluate(sig, st, now)
    assert not d.approved
    assert any(needle in r for r in d.reasons), d.reasons


def test_tilt_cooldown_expires():
    st = state(consecutive_losses=2, last_loss_at=NOW - timedelta(minutes=16))
    assert RM.evaluate(stock(), st, NOW).approved


def test_drawdown_blocks():
    st = state(equity=8_900, peak_equity=10_000, day_start_equity=8_900, week_start_equity=8_900)
    d = RM.evaluate(stock(), st, NOW)
    assert any("drawdown" in r for r in d.reasons)


def test_crypto_any_hour_by_default():
    sig = Signal("ETH-USD", AssetClass.CRYPTO, "C", 3000.0, 2970.0, target2=3200.0)
    assert RM.evaluate(sig, state(AssetClass.CRYPTO, 3000), et(18, 59, day=12)).approved


def test_fees_make_tight_crypto_stops_a_skip():
    # 0.3% stop, 2R target: 0.5%/side fees eat the edge
    sig = Signal("ETH-USD", AssetClass.CRYPTO, "B", 3000.0, 2991.0)
    d = RM.evaluate(sig, state(AssetClass.CRYPTO, 3000), NOW)
    assert not d.approved and any("after fees" in r for r in d.reasons)
