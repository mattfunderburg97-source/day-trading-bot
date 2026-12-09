import pytest

from helpers import et
from tradebot.journal import Journal


def test_manual_trade_and_stats(tmp_path):
    j = Journal(":memory:")
    j.add_manual_trade(account="webull", asset_class="stock", symbol="aapl", setup="A: ORB", entry=40, stop=39.6,
                       exit_price=40.8, qty=62, opened_at=et(9, 50), note="clean")
    j.add_manual_trade(account="webull", asset_class="stock", symbol="TSLA", setup="A: ORB", entry=200, stop=198,
                       exit_price=198, qty=10, opened_at=et(10, 30), mistake_tag="chased", followed_rules=False)
    (a,) = [s for s in j.stats() if s.setup == "A: ORB"]
    assert a.trades == 2 and a.win_rate == 0.5
    assert a.avg_win_r == pytest.approx(2.0) and a.avg_loss_r == pytest.approx(1.0)
    assert a.expectancy_r == pytest.approx(0.5)
    out = tmp_path / "x.csv"
    assert j.export_csv(out) == 2 and "AAPL" in out.read_text()


def test_manual_trade_validates():
    j = Journal(":memory:")
    with pytest.raises(ValueError):
        j.add_manual_trade(account="w", asset_class="stock", symbol="X", setup="A", entry=10, stop=11,
                           exit_price=12, qty=1, opened_at=et(10, 0))
    with pytest.raises(ValueError):
        j.add_manual_trade(account="w", asset_class="stock", symbol="X", setup="A", entry=10, stop=9,
                           exit_price=12, qty=1, opened_at=et(10, 0), mistake_tag="yolo")
