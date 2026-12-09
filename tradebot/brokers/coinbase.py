"""Coinbase Advanced adapter: read-only + dry-run in v0.1.

* Reads (balances) use a CDP key with VIEW permission, if you set one.
* Orders are NEVER sent. dry_run=True simulates limit-order fills locally with
  the maker fee, so journal numbers look like real Coinbase trades.
* Coinbase has no real sandbox, so live orders would be real money. That path
  does not exist in this version; asking for it raises BrokerSafetyError.
"""
from __future__ import annotations

import os

from ..config import LIVE_TRADING_ENABLED
from ..models import Fill, OrderPlan
from .base import BrokerSafetyError
from .paper import PaperBroker


class CoinbaseBroker:
    name = "coinbase"
    mode = "dry-run"

    def __init__(self, dry_run: bool = True, fee_rate: float = 0.005, client=None):
        if not dry_run:
            raise BrokerSafetyError(
                "Coinbase live orders are not available in v0.1 "
                f"(LIVE_TRADING_ENABLED={LIVE_TRADING_ENABLED}, and no live path is implemented)."
            )
        self._sim = PaperBroker("coinbase-dry", fee_rate=fee_rate)
        self._client = client

    @property
    def is_paper(self) -> bool:
        return True

    def _read_client(self):
        if self._client is None:
            key, secret = os.environ.get("COINBASE_API_KEY"), os.environ.get("COINBASE_API_SECRET")
            if not key or not secret:
                raise RuntimeError("Set COINBASE_API_KEY / COINBASE_API_SECRET (a VIEW-only CDP key).")
            try:
                from coinbase.rest import RESTClient
            except ImportError as e:  # pragma: no cover
                raise RuntimeError("Install: pip install 'tradebot[coinbase]'") from e
            self._client = RESTClient(api_key=key, api_secret=secret)
        return self._client

    def balances(self) -> dict[str, float]:
        """Read-only: available balance per currency."""
        res = self._read_client().get_accounts()
        accts = res["accounts"] if isinstance(res, dict) else res.accounts
        out = {}
        for a in accts:
            a = a if isinstance(a, dict) else a.to_dict()
            v = float(a["available_balance"]["value"])
            if v:
                out[a["currency"]] = v
        return out

    def place_entry(self, plan: OrderPlan) -> Fill:
        return self._sim.place_entry(plan)

    def update_stop(self, symbol: str, qty: float, stop: float) -> None:
        self._sim.update_stop(symbol, qty, stop)

    def place_exit(self, symbol: str, qty: float, price: float, reason: str) -> Fill:
        return self._sim.place_exit(symbol, qty, price, reason)
