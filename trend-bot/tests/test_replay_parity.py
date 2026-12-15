"""Parity check: the live engine + TargetWeight strategy must trade on exactly the days the
backtester's signal changes, when replaying real BTC history day by day."""
import csv
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from bot.backtest import load_bars
from bot.brokers.paper import PaperBroker
from bot.data import PriceFeed
from bot.engine import Engine
from bot.journal import Journal
from bot.models import AssetClass, Instrument
from bot.risk import RiskLimits, RiskManager
from bot.signals import trend_sma
from bot.strategies.target_weight import TargetWeight

DATA = Path(__file__).resolve().parent.parent / "data_hist" / "BTC-USD.csv"
BTC = Instrument("BTC-USD", AssetClass.CRYPTO, qty_step=0.0001)


class Replay(PriceFeed):
    def __init__(self):
        self.px = None

    def price(self, inst):
        return self.px


@pytest.mark.skipif(not DATA.exists(), reason="historical data not downloaded")
def test_engine_trades_on_same_days_as_backtester(tmp_path):
    bars = load_bars(DATA)
    start = len(bars.close) - 730
    seed_dir = tmp_path / "h"
    seed_dir.mkdir()
    with (seed_dir / "BTC-USD.csv").open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["date", "open", "high", "low", "close", "volume"])
        for d, c in zip(bars.dates[:start], bars.close[:start]):
            w.writerow([d, c, c, c, c, 0])

    strat = TargetWeight([BTC], "trend_sma", {"n": 100}, allocation=50_000, history_dir=seed_dir)
    strat._synced.add("BTC-USD")                     # compare pure daily decisions
    feed = Replay()
    e = Engine([BTC], PaperBroker(1_000_000), feed, Journal(tmp_path / "j.db", "t"),
               RiskManager(RiskLimits(1e12, 1e12, 10, 0.99, 0.99)), [strat])
    for i in range(start, len(bars.close)):
        day = datetime.fromisoformat(bars.dates[i]).replace(tzinfo=timezone.utc)
        feed.px = bars.close[i]
        e.step(day + timedelta(hours=23, minutes=55))         # last price of day i = its close
        e.step(day + timedelta(days=1, minutes=5))            # rollover -> decision on close i
    engine_days = [r["time"][:10] for r in e.journal.query("SELECT time FROM fills")]
    # backtester: weight changes at close i are traded on the rollover just after day i
    w = trend_sma(bars.close, n=100)
    bt_days = [(datetime.fromisoformat(bars.dates[i]) + timedelta(days=1)).date().isoformat()
               for i in range(start, len(bars.close)) if w[i] != w[i - 1] and i > start]
    # first decision may also trade if the initial weight was already 1
    if w[start] == 1:
        bt_days.insert(0, (datetime.fromisoformat(bars.dates[start]) + timedelta(days=1)).date().isoformat())
    assert engine_days == bt_days and len(engine_days) > 5
