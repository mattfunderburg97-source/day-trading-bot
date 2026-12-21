"""Setup K: copy chosen Hyperliquid traders' new longs (paper, risk-gated)."""
from datetime import datetime, timedelta, timezone

from tradebot.brokers import PaperBroker
from tradebot.config import RiskConfig
from tradebot.copytrade import CopyTrader, CopyWatcher, Hyperliquid, copy_signal, label, pick_leaders
from tradebot.gateway import OrderGateway
from tradebot.journal import Journal
from tradebot.models import AssetClass, Bar
from tradebot.risk import RiskManager

UTC = timezone.utc
T0 = datetime(2026, 12, 21, 15, 0, tzinfo=UTC)
A = "0x8af700ba841f30e0a3fcb0ee4c4a9d223e1efa05"
B = "0x03b9000000000000000000000000000000030fa"
COINS = ["BTC-USD", "ETH-USD", "SOL-USD"]


class FakeHL(Hyperliquid):
    """Serves scripted clearinghouseState snapshots: snaps[addr] = list of {coin: (szi, value)}."""

    def __init__(self, snaps, acct=1_000_000.0, board=None):
        self.snaps, self.acct, self.board, self.calls = snaps, acct, board or [], 0
        super().__init__(post=self._fake_post, get=lambda url: {"leaderboardRows": self.board})

    def _fake_post(self, body):
        self.calls += 1
        seq = self.snaps[body["user"]]
        pos = seq.pop(0) if len(seq) > 1 else seq[0]
        if pos == "error":
            raise OSError("timeout")
        return {"marginSummary": {"accountValue": str(self.acct)},
                "assetPositions": [{"position": {"coin": c, "szi": str(s), "positionValue": str(v)}}
                                   for c, (s, v) in pos.items()]}


def test_first_look_is_baseline_only_then_new_longs_and_closes():
    hl = FakeHL({A: [{"BTC": (2, 100_000)},                                 # already long BTC: never copied
                     {"BTC": (2, 100_000), "ETH": (50, 60_000), "AVAX": (9, 50_000)},  # new ETH long; AVAX not ours
                     {"BTC": (0, 0), "ETH": (-5, 6_000)}]})                  # BTC closed, ETH flipped short
    w = CopyWatcher(hl, COINS)
    assert w.poll([A]) == []
    assert [(e.kind, e.symbol) for e in w.poll([A])] == [("open", "ETH-USD")]
    assert sorted((e.kind, e.symbol) for e in w.poll([A])) == [("close", "BTC-USD"), ("close", "ETH-USD")]


def test_shorts_and_tiny_positions_are_ignored():
    hl = FakeHL({A: [{}, {"SOL": (-100, 90_000), "ETH": (1, 5_000)}]})  # short; ETH is 0.5% of the account
    w = CopyWatcher(hl, COINS, min_share=0.01)
    w.poll([A])
    assert w.poll([A]) == []


def test_api_error_keeps_the_old_snapshot():
    hl = FakeHL({A: [{"BTC": (1, 50_000)}, "error", {"BTC": (1, 50_000), "SOL": (300, 40_000)}]})
    w = CopyWatcher(hl, COINS)
    w.poll([A])
    assert w.poll([A]) == [] and A in w.errors
    assert [(e.kind, e.symbol) for e in w.poll([A])] == [("open", "SOL-USD")] and A not in w.errors


def _row(addr, acct, alltime, month, week, month_vlm):
    return {"ethAddress": addr, "accountValue": str(acct),
            "windowPerformances": [["day", {"pnl": "0", "vlm": "0"}], ["week", {"pnl": str(week), "vlm": "0"}],
                                   ["month", {"pnl": str(month), "vlm": str(month_vlm)}],
                                   ["allTime", {"pnl": str(alltime), "vlm": "0"}]]}


def test_pick_leaders_wants_steady_profit_and_skips_market_makers():
    rows = [_row("0xAA", 5e6, 9e6, 1e5, 1e4, 2e7),      # good
            _row("0xBB", 5e6, 2e7, 1e5, 0, 1e9),        # 200x turnover: market maker
            _row("0xCC", 5e6, 3e7, -1e5, 1e4, 2e7),     # losing this month
            _row("0xDD", 1e5, 9e6, 1e5, 1e4, 1e6),      # account too small
            _row("0xEE", 2e6, 1e6, 5e4, 0, 4e6),        # good, less all-time profit
            {"ethAddress": "0xFF"}]                      # malformed row
    assert pick_leaders(rows, n=5) == ["0xaa", "0xee"]


def test_copy_signal_stop_from_atr_clamped():
    bars = [Bar(T0 - timedelta(hours=40 - i), 100, 100.5, 99.5, 100, 1) for i in range(40)]  # ATR ~1.0
    s = copy_signal("ETH-USD", A, 100.0, bars, T0)
    assert s.setup == "K: copy 0x8af7..fa05" and s.asset_class is AssetClass.CRYPTO
    assert round(s.entry - s.stop, 6) == 1.5 and round(s.target2 - s.entry, 6) == 3.0
    assert round(copy_signal("ETH-USD", A, 100.0, [], T0).stop, 6) == 98.0          # no bars: 2%
    wild = [Bar(b.ts, 100, 110, 90, 100, 1) for b in bars]
    assert round(copy_signal("ETH-USD", A, 100.0, wild, T0).stop, 6) == 96.0        # capped at 4%


def _trader(hl, prices, addresses=A):
    cfg = RiskConfig.explore(crypto_fee_rate=0.0025)
    j = Journal(":memory:")
    gw = OrderGateway("coinbase", AssetClass.CRYPTO, PaperBroker("p", fee_rate=cfg.crypto_fee_rate), j, 3000.0,
                      RiskManager(cfg))
    bars = lambda s, m, n: [Bar(T0 - timedelta(hours=40 - i), 100, 100.5, 99.5, 100, 1) for i in range(40)]
    return CopyTrader(gw, hl, COINS, addresses, quote=lambda s: prices[s], bars=bars, poll_seconds=60,
                      log=lambda m: None), gw, j


def test_copy_opens_through_the_risk_gate_and_closes_when_leader_closes():
    hl = FakeHL({A: [{}, {"ETH": (50, 60_000)}, {"ETH": (50, 60_000)}, {}]})
    prices = {"ETH-USD": 100.0}
    ct, gw, j = _trader(hl, prices)
    assert ct.step(T0) == []                                    # baseline
    assert ct.step(T0 + timedelta(seconds=30)) == [] and hl.calls == 1   # too soon: no API call
    out = ct.step(T0 + timedelta(minutes=1))
    assert "copy 0x8af7..fa05 opened ETH-USD" in out[0]
    t = j.open_trades("coinbase")[0]
    assert t["setup"] == label(A) and t["who"] == "copy 0x8af7..fa05"
    assert t["target2"] > 103.0                                  # widened to 2R after fees
    ct.step(T0 + timedelta(minutes=2))                           # still holding
    assert len(j.open_trades("coinbase")) == 1
    prices["ETH-USD"] = 102.0
    out = ct.step(T0 + timedelta(minutes=3))
    assert "closed ETH-USD" in out[0] and j.open_trades("coinbase") == []


def test_paused_bot_does_not_copy():
    hl = FakeHL({A: [{}, {"ETH": (50, 60_000)}]})
    ct, gw, j = _trader(hl, {"ETH-USD": 100.0})
    ct.step(T0)
    out = ct.step(T0 + timedelta(minutes=1), paused="manual pause")
    assert "not copied, bot is paused" in out[0] and j.open_trades("coinbase") == []


def test_auto_mode_follows_the_leaderboard_and_refreshes_daily():
    board = [_row(A, 5e6, 9e6, 1e5, 1e4, 2e7)]
    hl = FakeHL({A: [{}]}, board=board)
    ct, _, _ = _trader(hl, {}, addresses="auto")
    assert ct.leaders(T0) == [A]
    board.append(_row(B, 5e6, 9e7, 1e5, 1e4, 2e7))
    assert ct.leaders(T0 + timedelta(hours=1)) == [A]            # cached
    assert ct.leaders(T0 + timedelta(hours=25)) == [B, A]


def test_copy_trading_is_off_without_addresses(monkeypatch):
    monkeypatch.delenv("COPY_ADDRESSES", raising=False)
    assert CopyTrader.from_env(None, COINS, None, None) is None
