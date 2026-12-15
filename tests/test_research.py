import math
import random

import pytest

from tradebot.research.backtest import Bars, run
from tradebot.research.signals import SIGNALS, ema, rsi, sma, vol_target


def walk(n=800, seed=0):
    rng, p, out = random.Random(seed), 100.0, []
    for _ in range(n):
        p *= math.exp(rng.gauss(0.0003, 0.02))
        out.append(p)
    return out


PARAMS = {"trend_sma": {"n": 50}, "sma_cross": {"fast": 10, "slow": 50}, "donchian": {"entry": 30, "exit": 10, "short": True},
          "tsmom": {"lookbacks": (20, 60), "short": True}, "rsi2_reversion": {"trend_n": 100},
          "ema_trend_volnorm": {}, "buy_hold": {}}


@pytest.mark.parametrize("name", list(SIGNALS))
def test_signals_are_causal(name):
    """Weights up to bar t must not change when future bars are removed (no look-ahead)."""
    c = walk()
    full = SIGNALS[name](c, **PARAMS[name])
    for cut in (150, 400, 799):
        part = SIGNALS[name](c[:cut], **PARAMS[name])
        assert part == full[:cut], f"{name} looks ahead at cut {cut}"
    assert all(-1 <= w <= 1 for w in full)


def test_indicators_match_reference():
    x = [1, 2, 3, 4, 5, 6]
    assert sma(x, 3) == [None, None, 2, 3, 4, 5]
    assert ema([5] * 10, 3)[-1] == pytest.approx(5)
    assert rsi([1, 2, 3, 4, 5, 6], 2)[-1] == 100.0
    assert rsi([6, 5, 4, 3, 2, 1], 2)[-1] == pytest.approx(0.0)


def test_vol_target_caps_leverage():
    c = walk()
    w = vol_target([1.0] * len(c), c, target=10.0, n=20)   # absurd target
    assert max(w) == pytest.approx(1.0)


def test_backtest_buy_hold_matches_price_without_costs():
    c = walk(300)
    bars = Bars("X-USD", [str(i) for i in range(300)], c, c, continuous=True)
    r = run(bars, [1.0] * 300, "bh", cost_per_side=0)
    assert r.equity[-1] == pytest.approx(c[-1] / c[0])


def test_backtest_stock_fill_next_open_ignores_first_gap():
    # Signal at close 0, fill at open 1: the close0 -> open1 gap must NOT be earned.
    bars = Bars("X", ["d0", "d1"], [100, 120], [100, 120], continuous=False)
    r = run(bars, [1.0, 1.0], "x", cost_per_side=0)
    assert r.equity[-1] == pytest.approx(1.0)
    bars = Bars("X", ["d0", "d1", "d2"], [100, 100, 110], [100, 105, 121], continuous=False)
    r = run(bars, [1.0, 1.0, 1.0], "x", cost_per_side=0)
    assert r.equity[-1] == pytest.approx(1.21)       # 105/100 * 110/105 * 121/110


def test_backtest_costs_and_drawdown():
    c = [100, 100, 100, 100]
    bars = Bars("X-USD", list("abcd"), c, c, continuous=True)
    r = run(bars, [1, 0, 1, 0], "flip", cost_per_side=0.01)
    assert r.equity[-1] == pytest.approx(0.99 ** 3)
    assert r.trades and r.max_drawdown == pytest.approx(1 - 0.99 ** 3)


def test_shorts_profit_when_price_falls():
    c = [100, 90, 81]
    bars = Bars("X-USD", list("abc"), c, c, continuous=True)
    r = run(bars, [-1, -1, -1], "short", cost_per_side=0)
    assert r.equity[-1] == pytest.approx(1.1 * 1.1)


def test_research_reproduces_documented_portfolio_numbers():
    """The headline numbers in docs/research/RESEARCH.md come from this code and data."""
    from tradebot.research.portfolio_study import PORTFOLIOS, combine
    s = combine(PORTFOLIOS["Trend bot (same 40/60 split)"]).summary()
    assert s["sharpe"] == pytest.approx(1.18, abs=0.01)
    assert s["max_dd"] == pytest.approx(0.11, abs=0.01)
