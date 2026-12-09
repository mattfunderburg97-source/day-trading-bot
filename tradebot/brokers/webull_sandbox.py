"""Webull OpenAPI adapter, locked to the sandbox/test environment.

Uses the official SDK (pip install 'tradebot[webull]'). Keys come from env vars
set on Matthew's machine; nothing is ever written to disk or logs.

Status: written against Webull's published docs (order_v3.place_order with
LIMIT / STOP_LOSS orders). Run `tradebot webull-check` against the sandbox
before trusting it; field names may need a small fix on first contact.
"""
from __future__ import annotations

import os
import uuid

from ..models import Fill, OrderPlan
from .base import BrokerSafetyError

TEST_HOST_MARKERS = ("sandbox", "uat", "test")


def assert_test_endpoint(endpoint: str) -> None:
    if not endpoint or not any(m in endpoint.lower() for m in TEST_HOST_MARKERS):
        raise BrokerSafetyError(
            f"Refusing Webull endpoint {endpoint!r}: v0.1 only talks to the sandbox/test environment."
        )


class WebullSandboxBroker:
    name = "webull"
    mode = "sandbox"

    def __init__(self, client=None, account_id: str | None = None, endpoint: str | None = None):
        self.endpoint = endpoint or os.environ.get("WEBULL_ENDPOINT", "")
        assert_test_endpoint(self.endpoint)
        self.account_id = account_id or os.environ.get("WEBULL_ACCOUNT_ID", "")
        self._client = client or self._make_client()
        self._stop_orders: dict[str, str] = {}

    @property
    def is_paper(self) -> bool:
        return True

    def _make_client(self):
        try:
            from webull.core.client import ApiClient
            from webull.trade.trade_client import TradeClient
        except ImportError as e:  # pragma: no cover - depends on optional extra
            raise RuntimeError("Install the Webull SDK: pip install 'tradebot[webull]'") from e
        key, secret = os.environ.get("WEBULL_APP_KEY"), os.environ.get("WEBULL_APP_SECRET")
        if not key or not secret:
            raise RuntimeError("Set WEBULL_APP_KEY and WEBULL_APP_SECRET in your .env (sandbox keys).")
        region = os.environ.get("WEBULL_REGION", "us")
        api = ApiClient(key, secret, region)
        api.add_endpoint(region, self.endpoint)
        return TradeClient(api)

    # --- helpers -----------------------------------------------------------
    def _orders_api(self):
        return getattr(self._client, "order_v3", None) or self._client.order_v2

    def _send(self, order: dict) -> str:
        res = self._orders_api().place_order(self.account_id, [order])
        if getattr(res, "status_code", 200) != 200:
            raise RuntimeError(f"Webull rejected order: {getattr(res, 'text', res)}")
        return order["client_order_id"]

    @staticmethod
    def _order(symbol: str, side: str, qty: float, order_type: str, **px) -> dict:
        o = {
            "client_order_id": uuid.uuid4().hex,
            "combo_type": "NORMAL",
            "symbol": symbol,
            "instrument_type": "EQUITY",
            "market": "US",
            "order_type": order_type,
            "quantity": str(int(qty)),
            "support_trading_session": "CORE",
            "side": side,
            "time_in_force": "DAY",
            "entrust_type": "QTY",
        }
        o.update({k: f"{v:.2f}" for k, v in px.items()})
        return o

    # --- Broker API ----------------------------------------------------------
    def accounts(self):
        res = self._client.account_v2.get_account_list()
        return res.json()

    def place_entry(self, plan: OrderPlan) -> Fill:
        s = plan.signal
        oid = self._send(self._order(s.symbol, "BUY", plan.quantity, "LIMIT", limit_price=s.entry))
        # Resting stop goes in right after the entry (rulebook: never a mental stop).
        self._stop_orders[s.symbol] = self._send(
            self._order(s.symbol, "SELL", plan.quantity, "STOP_LOSS", stop_price=s.stop)
        )
        return Fill(s.symbol, "BUY", plan.quantity, s.entry, 0.0, oid, "submitted")

    def _cancel_stop(self, symbol: str) -> None:
        cid = self._stop_orders.pop(symbol, None)
        if cid:
            self._client.order_v2.cancel_order(self.account_id, cid)

    def update_stop(self, symbol: str, qty: float, stop: float) -> None:
        self._cancel_stop(symbol)
        if qty > 0:
            self._stop_orders[symbol] = self._send(self._order(symbol, "SELL", qty, "STOP_LOSS", stop_price=stop))

    def place_exit(self, symbol: str, qty: float, price: float, reason: str) -> Fill:
        oid = self._send(self._order(symbol, "SELL", qty, "LIMIT", limit_price=price))
        return Fill(symbol, "SELL", qty, price, 0.0, oid, "submitted")
