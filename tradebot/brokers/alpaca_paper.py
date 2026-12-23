"""Alpaca adapter, locked to Alpaca's PAPER trading API.

Keys come from env vars on your machine (.env): APCA_API_KEY_ID and APCA_API_SECRET_KEY.
Create them in the Alpaca dashboard while the PAPER account is selected. Paper keys
do not work against the live API, and this adapter refuses any host except
paper-api.alpaca.markets, so it cannot place a live order.

Stocks: market entry, then a resting stop order at Alpaca as a backup to the bot's own
stop checks. Exits cancel that stop first. Crypto (symbols like BTC-USD, sent as BTC/USD):
market orders only; the bot's gateway enforces the stop.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
import uuid

from ..models import Fill, OrderPlan
from .base import BrokerSafetyError, OrderRejected

PAPER_HOST = "https://paper-api.alpaca.markets"


def assert_paper_host(base_url: str) -> None:
    if base_url.rstrip("/") != PAPER_HOST:
        raise BrokerSafetyError(f"Refusing Alpaca host {base_url!r}: only {PAPER_HOST} (paper) is allowed.")


def alpaca_symbol(symbol: str) -> str:
    """BTC-USD -> BTC/USD (Alpaca crypto pairs); stock tickers unchanged."""
    s = symbol.upper()
    return s.replace("-", "/") if "-" in s else s


class AlpacaPaperBroker:
    mode = "paper"

    def __init__(self, name: str = "alpaca-paper", key_id: str | None = None, secret: str | None = None,
                 base_url: str = PAPER_HOST, request=None, poll_seconds: float = 0.5, polls: int = 10,
                 server_stops: bool = True):
        assert_paper_host(base_url)
        self.name = name
        self.base_url = base_url.rstrip("/")
        self._key = key_id if key_id is not None else os.environ.get("APCA_API_KEY_ID", "")
        self._secret = secret if secret is not None else os.environ.get("APCA_API_SECRET_KEY", "")
        if request is None and not (self._key and self._secret):
            raise BrokerSafetyError("APCA_API_KEY_ID / APCA_API_SECRET_KEY are not set (see .env.example)")
        self._request = request or self._http
        self.poll_seconds, self.polls = poll_seconds, polls
        self._stop_orders: dict[str, str] = {}
        self.server_stops = server_stops   # False: no resting stop orders; the gateway exits

    @property
    def is_paper(self) -> bool:
        return True

    # --- HTTP ---------------------------------------------------------------
    def _http(self, method: str, path: str, body: dict | None = None) -> dict | list:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base_url + path, data=data, method=method, headers={
            "APCA-API-KEY-ID": self._key, "APCA-API-SECRET-KEY": self._secret,
            "Content-Type": "application/json", "User-Agent": "tradebot",
        })
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:   # surface Alpaca's message, never the keys
            raise RuntimeError(f"Alpaca {method} {path}: HTTP {e.code} {e.read()[:300]!r}") from None
        return json.loads(raw) if raw else {}

    # --- read-only ------------------------------------------------------------
    def account(self) -> dict:
        return self._request("GET", "/v2/account")

    def positions(self) -> list:
        return self._request("GET", "/v2/positions")

    # --- orders -----------------------------------------------------------------
    def _market(self, symbol: str, side: str, qty: float) -> dict:
        crypto = "-" in symbol
        return self._request("POST", "/v2/orders", {
            "symbol": alpaca_symbol(symbol), "qty": f"{qty:g}", "side": side, "type": "market",
            "time_in_force": "gtc" if crypto else "day", "client_order_id": f"tb-{uuid.uuid4().hex[:20]}",
        })

    def _wait_fill(self, order: dict, fallback_price: float) -> tuple[float, str]:
        oid = order.get("id")
        for _ in range(self.polls):
            if order.get("status") == "filled" and order.get("filled_avg_price"):
                return float(order["filled_avg_price"]), "filled"
            if order.get("status") in ("canceled", "rejected", "expired"):
                raise RuntimeError(f"Alpaca order {oid} {order.get('status')}")
            time.sleep(self.poll_seconds)
            order = self._request("GET", f"/v2/orders/{oid}")
        if order.get("status") == "filled" and order.get("filled_avg_price"):
            return float(order["filled_avg_price"]), "filled"
        return fallback_price, "submitted"   # e.g. market closed: Alpaca queues it

    def place_entry(self, plan: OrderPlan) -> Fill:
        sig = plan.signal
        short = sig.side == "SELL"
        if short and "-" in sig.symbol:
            raise BrokerSafetyError("no crypto shorts")
        try:
            o = self._market(sig.symbol, "sell" if short else "buy", plan.quantity)
        except RuntimeError as e:   # Alpaca said no (wash-trade check, buying power...): nothing bought
            raise OrderRejected(str(e)) from None
        px, status = self._wait_fill(o, sig.entry)
        if "-" not in sig.symbol:
            self.update_stop(sig.symbol, plan.quantity, sig.stop, side="BUY" if short else "SELL")
        return Fill(sig.symbol, sig.side, plan.quantity, px, 0.0, str(o.get("id", "")), status)

    def update_stop(self, symbol: str, qty: float, stop: float, side: str = "SELL") -> None:
        if "-" in symbol or not self.server_stops:
            return   # crypto (or server_stops off): the gateway watches the stop
        self._cancel_stop(symbol)
        o = self._request("POST", "/v2/orders", {
            "symbol": symbol, "qty": f"{int(qty)}", "side": side.lower(), "type": "stop",
            "stop_price": f"{stop:.2f}", "time_in_force": "gtc",
        })
        self._stop_orders[symbol] = str(o.get("id", ""))

    def _cancel_stop(self, symbol: str) -> None:
        oid = self._stop_orders.pop(symbol, None)
        if oid:
            try:
                self._request("DELETE", f"/v2/orders/{oid}")
            except RuntimeError:
                pass   # already filled or cancelled

    def place_exit(self, symbol: str, qty: float, price: float, reason: str, side: str = "SELL") -> Fill:
        """side "SELL" closes a long; "BUY" buys back (covers) a short."""
        if qty <= 0:
            raise ValueError("exit qty must be positive")
        self._cancel_stop(symbol)
        o = self._market(symbol, side.lower(), qty)
        px, status = self._wait_fill(o, price)
        return Fill(symbol, side, qty, px, 0.0, str(o.get("id", "")), status)
