import pytest

from helpers import et
from tradebot.brokers import BrokerSafetyError
from tradebot.brokers.coinbase import CoinbaseBroker
from tradebot.brokers.webull_sandbox import WebullSandboxBroker, assert_test_endpoint
from tradebot.data.coinbase_public import CoinbasePublicData
from tradebot.models import AssetClass, OrderPlan, Signal


class FakeRes:
    status_code = 200

    def json(self):
        return [{"account_id": "SANDBOX1"}]


class FakeOrders:
    def __init__(self):
        self.sent, self.cancelled = [], []

    def place_order(self, account_id, orders):
        self.sent.extend(orders)
        return FakeRes()

    def cancel_order(self, account_id, cid):
        self.cancelled.append(cid)
        return FakeRes()


class FakeWebull:
    def __init__(self):
        self.order_v3 = self.order_v2 = FakeOrders()
        self.account_v2 = type("A", (), {"get_account_list": lambda self: FakeRes()})()


@pytest.mark.parametrize("host", ["api.webull.com", "openapi.webull.com", ""])
def test_webull_refuses_production_hosts(host):
    with pytest.raises(BrokerSafetyError):
        assert_test_endpoint(host)


def test_webull_sandbox_sends_limit_then_resting_stop():
    fake = FakeWebull()
    b = WebullSandboxBroker(client=fake, account_id="SANDBOX1", endpoint="api.sandbox.webull.com")
    plan = OrderPlan(Signal("AAPL", AssetClass.STOCK, "A", 40.0, 39.6), 62, 24.8, 2480)
    f = b.place_entry(plan)
    entry, stop = fake.order_v3.sent
    assert entry["order_type"] == "LIMIT" and entry["limit_price"] == "40.00" and entry["side"] == "BUY"
    assert stop["order_type"] == "STOP_LOSS" and stop["stop_price"] == "39.60" and stop["quantity"] == "62"
    assert f.status == "submitted"
    b.update_stop("AAPL", 31, 40.0)
    assert fake.order_v2.cancelled == [stop["client_order_id"]]
    assert b.accounts() == [{"account_id": "SANDBOX1"}]


def test_coinbase_live_is_impossible():
    with pytest.raises(BrokerSafetyError):
        CoinbaseBroker(dry_run=False)


def test_coinbase_dry_run_charges_maker_fee_and_sends_nothing():
    b = CoinbaseBroker(dry_run=True, fee_rate=0.005, client=object())
    plan = OrderPlan(Signal("BTC-USD", AssetClass.CRYPTO, "C", 90_000.0, 89_100.0), 0.006, 6, 540)
    f = b.place_entry(plan)
    assert f.status == "simulated" and f.fee == pytest.approx(540 * 0.005)


def test_coinbase_public_candles_parse_and_drop_forming_bar():
    end = et(10, 2)  # mid-bar
    calls = []

    def fetch(url):
        calls.append(url)
        base = int(et(9, 50).timestamp())
        return {"candles": [
            {"start": str(base + 600), "open": "3", "high": "3", "low": "3", "close": "3", "volume": "1"},
            {"start": str(base), "open": "1", "high": "2", "low": "0.5", "close": "1.5", "volume": "10"},
            {"start": str(base + 300), "open": "1.5", "high": "2", "low": "1", "close": "2", "volume": "5"},
        ]}

    bars = CoinbasePublicData(fetch=fetch).bars("BTC-USD", 5, 10, end=end)
    assert [b.close for b in bars] == [1.5, 2.0]  # 10:00 bar is still forming at 10:02
    assert "granularity=FIVE_MINUTE" in calls[0] and "/BTC-USD/candles" in calls[0]
