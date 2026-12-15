"""Price feeds. The simulated feed lets the whole bot run offline for paper testing."""
from __future__ import annotations

import math
import random
from abc import ABC, abstractmethod

from .models import Instrument


class PriceFeed(ABC):
    @abstractmethod
    def price(self, instrument: Instrument) -> float | None:
        """Latest price, or None if unavailable (bot skips that symbol this tick)."""

    def advance(self, open_symbols: set[str] | None = None) -> None:
        """Move to the next tick. Live feeds can ignore this."""


class SimulatedFeed(PriceFeed):
    """Geometric Brownian motion per symbol. Deterministic with a seed, so tests are repeatable."""

    def __init__(self, start_prices: dict[str, float], vol_per_tick: float | dict[str, float] = 0.001,
                 drift_per_tick: float = 0.0, seed: int | None = 42):
        self._prices = dict(start_prices)
        self._vol = vol_per_tick if isinstance(vol_per_tick, dict) else {s: vol_per_tick for s in start_prices}
        self._drift = drift_per_tick
        self._rng = random.Random(seed)
        # Slow regime swings so trend strategies have something to find.
        self._phase = {s: self._rng.uniform(0, 2 * math.pi) for s in start_prices}
        self._t = 0

    def price(self, instrument: Instrument) -> float | None:
        return self._prices.get(instrument.symbol)

    def advance(self, open_symbols: set[str] | None = None) -> None:
        """Prices only move while their market is open, so there are no fake weekend gaps."""
        self._t += 1
        for sym, p in self._prices.items():
            if open_symbols is not None and sym not in open_symbols:
                continue
            vol = self._vol[sym]
            trend = 0.3 * vol * math.sin(self._t / 180 + self._phase[sym])
            shock = self._rng.gauss(self._drift + trend, vol)
            self._prices[sym] = max(0.01, p * math.exp(shock))


# ---------------------------------------------------------------- live feeds
# These run on YOUR laptop. They could not be exercised against the real services from the
# build machine (its network blocks exchange hosts), so tests use recorded responses.

import json as _json
import time as _time
import urllib.parse as _up
import urllib.request as _ur


def _http_json(url: str, timeout: float = 5.0):
    req = _ur.Request(url, headers={"User-Agent": "paper-trading-bot/0.1", "Accept": "application/json"})
    with _ur.urlopen(req, timeout=timeout) as r:
        return _json.loads(r.read())


class _HttpFeed(PriceFeed):
    """Shared cache + circuit breaker: after a failure, the source is skipped for a back-off
    period (doubling up to 5 min) so a dead API can't stall every tick on timeouts."""

    def __init__(self, fetch, max_age_seconds: float):
        self._fetch, self._cache, self.max_age = fetch, {}, max_age_seconds
        self._down_until = 0.0
        self._backoff = 0.0

    def _get(self, key: str, url: str, parse):
        now = _time.monotonic()
        hit = self._cache.get(key)
        if hit and now - hit[1] < self.max_age:
            return hit[0]
        if now < self._down_until:
            raise ConnectionError(f"{type(self).__name__} backing off after errors")
        try:
            px = parse(self._fetch(url))
        except Exception:
            self._backoff = min(300.0, max(15.0, self._backoff * 2))
            self._down_until = now + self._backoff
            raise
        self._backoff = 0.0
        if px is not None:
            self._cache[key] = (px, now)
        return px


class CoinbaseFeed(_HttpFeed):
    """Coinbase Exchange public ticker (no account or key needed). Symbols like BTC-USD."""
    URL = "https://api.exchange.coinbase.com/products/{}/ticker"

    def __init__(self, fetch=_http_json, max_age_seconds: float = 5):
        super().__init__(fetch, max_age_seconds)

    def price(self, instrument: Instrument) -> float | None:
        sym = instrument.symbol
        return self._get(sym, self.URL.format(_up.quote(sym)), lambda d: float(d["price"]))


class FMPFeed(_HttpFeed):
    """Financial Modeling Prep quotes for stocks/ETFs (needs FMP_API_KEY). Crypto as BTCUSD."""
    URL = "https://financialmodelingprep.com/stable/quote-short?symbol={}&apikey={}"

    def __init__(self, api_key: str, fetch=_http_json, max_age_seconds: float = 30):
        if not api_key:
            raise ValueError("FMP feed needs FMP_API_KEY in .env")
        super().__init__(fetch, max_age_seconds)
        self._key = api_key

    def price(self, instrument: Instrument) -> float | None:
        sym = instrument.symbol.replace("-", "")
        return self._get(sym, self.URL.format(_up.quote(sym), _up.quote(self._key)),
                         lambda d: float(d[0]["price"]) if d else None)


class RoutedFeed(PriceFeed):
    """Sends each symbol to its configured source (sim / coinbase / fmp)."""

    def __init__(self, routes: dict[str, PriceFeed], default: PriceFeed):
        self.routes, self.default = routes, default

    def price(self, instrument: Instrument) -> float | None:
        return self.routes.get(instrument.symbol, self.default).price(instrument)

    def advance(self, open_symbols=None) -> None:
        for f in {id(f): f for f in [*self.routes.values(), self.default]}.values():
            f.advance(open_symbols)
