from datetime import timedelta

import pytest

from helpers import bar, et
from tradebot.brokers import BrokerSafetyError, PaperBroker
from tradebot.gateway import OrderGateway
from tradebot.journal import Journal
from tradebot.models import AssetClass, Signal

NOW = et(10, 0)


def gw(approver=None, fee=0.0):
    j = Journal(":memory:")
    return OrderGateway("webull", AssetClass.STOCK, PaperBroker(fee_rate=fee), j, 10_000.0, approver=approver)


def sig(sym="AAPL", entry=40.0, stop=39.0, target2=43.0, **kw):
    return Signal(sym, AssetClass.STOCK, "B: VWAP pullback", entry, stop, target2=target2, **kw)


def test_winner_takes_half_at_2r_moves_stop_then_final_target():
    g = gw()
    d = g.submit(sig(), NOW)
    assert d.approved and d.plan.quantity == 50
    (t,) = g.journal.open_trades()
    acts = g.on_bar("AAPL", bar(NOW, 40, 42.1, 39.8, 42.0), NOW)  # hits 2R (42)
    assert any("half at 2R" in a for a in acts)
    t = g.journal.get(t["id"])
    assert t["remaining_qty"] == 25 and t["stop"] == 40.0  # stop to entry
    g.on_bar("AAPL", bar(NOW + timedelta(minutes=5), 42, 43.2, 41.9, 43.1), NOW + timedelta(minutes=5))
    t = g.journal.get(t["id"])
    assert t["status"] == "closed"
    assert t["pnl"] == pytest.approx(25 * 2 + 25 * 3)
    assert t["r_multiple"] == pytest.approx(2.5)


def test_loser_stops_out_at_minus_1r():
    g = gw()
    g.submit(sig(), NOW)
    g.on_bar("AAPL", bar(NOW, 40, 40.2, 38.9, 39.0), NOW)
    (t,) = g.journal.closed_trades()
    assert t["r_multiple"] == pytest.approx(-1.0)


def test_gap_through_stop_fills_at_open():
    g = gw()
    g.submit(sig(), NOW)
    g.on_bar("AAPL", bar(NOW, 38.5, 38.7, 38.0, 38.2), NOW)
    (t,) = g.journal.closed_trades()
    assert t["exit_price"] == pytest.approx(38.5)


def test_bar_hitting_stop_and_target_assumes_stop():
    g = gw()
    g.submit(sig(), NOW)
    g.on_bar("AAPL", bar(NOW, 40, 42.5, 38.9, 41), NOW)
    (t,) = g.journal.closed_trades()
    assert t["pnl"] < 0


def test_three_losses_trip_kill_switch_and_block_new_entries():
    g = gw()
    for i, sym in enumerate(["AAA", "BBB", "CCC"]):
        t0 = NOW + timedelta(minutes=20 * i)
        assert g.submit(sig(sym), t0).approved
        g.on_bar(sym, bar(t0, 40, 40.1, 38.9, 39), t0)
    later = NOW + timedelta(hours=2)
    d = g.submit(sig("DDD"), later)
    assert not d.approved
    assert any("kill switch" in r for r in d.reasons)
    assert g.killed_today(later) == "daily limit hit"


def test_daily_loss_limit_blocks():
    g = gw()
    # one big paper loss of -$160 (> 1.5% of 10k) via a gap
    g.submit(sig(entry=40, stop=39), NOW)
    g.on_bar("AAPL", bar(NOW, 36.8, 37, 36, 36.5), NOW)
    d = g.submit(sig("MSFT"), NOW + timedelta(minutes=30))
    assert not d.approved and any("daily" in r or "kill" in r for r in d.reasons)


def test_never_widen_stop():
    g = gw()
    g.submit(sig(), NOW)
    (t,) = g.journal.open_trades()
    with pytest.raises(BrokerSafetyError):
        g.move_stop(t["id"], 38.0)
    g.move_stop(t["id"], 39.5)
    assert g.journal.get(t["id"])["stop"] == 39.5


def test_declined_approval_means_no_trade():
    g = gw(approver=lambda plan: False)
    d = g.submit(sig(), NOW)
    assert not d.approved and not g.journal.open_trades()


def test_end_of_day_flatten_and_orb_window():
    g = gw()
    g.submit(sig(exit_by_et="11:30"), NOW)
    acts = g.on_bar("AAPL", bar(et(11, 25), 40, 40.5, 39.5, 40.2), et(11, 30))
    assert any("window ended" in a for a in acts)


def test_every_decision_is_logged():
    g = gw()
    g.submit(sig(stop=41), NOW)  # block
    g.submit(sig(), NOW)  # pass + entry
    kinds = [e["kind"] for e in g.journal.events()]
    assert {"block", "pass", "entry"} <= set(kinds)


def test_refuses_live_broker():
    class Live(PaperBroker):
        @property
        def is_paper(self):
            return False

    with pytest.raises(BrokerSafetyError):
        OrderGateway("webull", AssetClass.STOCK, Live(), Journal(":memory:"), 10_000)


def test_state_survives_restart(tmp_path):
    path = tmp_path / "j.db"
    g = OrderGateway("webull", AssetClass.STOCK, PaperBroker(), Journal(path), 10_000)
    g.submit(sig(), NOW)
    g.on_bar("AAPL", bar(NOW, 40, 40.1, 38.9, 39), NOW)
    g2 = OrderGateway("webull", AssetClass.STOCK, PaperBroker(), Journal(path), 10_000)
    s = g2.state(NOW + timedelta(minutes=1))
    assert s.trades_today == 1 and s.losses_today == 1 and s.equity == pytest.approx(9_950)
