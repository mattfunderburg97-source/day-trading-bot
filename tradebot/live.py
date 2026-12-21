"""Live intraday prices for the dashboard's phone charts (GET /api/live).

The last 24 h of 5-minute closes for the crypto autopilot's coins and every open position, plus a
fresh last price so the line keeps moving between bars. Fetched only when a dashboard asks,
cached (5-minute bars until the next bar closes, the last price for LAST_TTL seconds) and fetched
a few at a time, so a phone polling every 15 s costs Coinbase about one small request per coin.
Read-only: nothing here touches the journal or a broker.
"""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Callable

BAR_MINUTES = 5
BARS_24H = 24 * 60 // BAR_MINUTES   # 288
LAST_TTL = 15.0


def _is_crypto(symbol: str) -> bool:
    return "-" in symbol


class LiveCharts:
    def __init__(self, coins_fn: Callable[[], list[str]], positions_fn: Callable[[], list[str]],
                 crypto_bars=None, crypto_last=None, stock_bars=None, clock=time.time, workers: int = 4):
        self.coins_fn, self.positions_fn = coins_fn, positions_fn
        self._crypto_bars, self._crypto_last, self._stock_bars = crypto_bars, crypto_last, stock_bars
        self.clock = clock
        self._bars: dict[str, tuple[float, list]] = {}   # symbol -> (bar boundary fetched for, bars)
        self._last: dict[str, tuple[float, float]] = {}  # symbol -> (fetched at, price)
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=workers)

    # --- data sources (lazy so tests and the preview need no network) ---------------------
    def _cb(self):
        if self._crypto_bars is None or self._crypto_last is None:
            from .data import CoinbasePublicData
            data = CoinbasePublicData()
            self._crypto_bars = self._crypto_bars or (lambda s: data.bars(s, BAR_MINUTES, BARS_24H))
            self._crypto_last = self._crypto_last or data.last_price
        return self._crypto_bars, self._crypto_last

    def _sb(self):
        if self._stock_bars is None:
            from .data.stocks import stock_bars
            self._stock_bars = lambda s: stock_bars(s, BAR_MINUTES, 2)[-BARS_24H:]
        return self._stock_bars

    def symbols(self) -> list[str]:
        out = []
        for s in list(self.positions_fn()) + list(self.coins_fn()):
            s = s.upper()
            if s not in out:
                out.append(s)
        return out

    def _series(self, symbol: str, now: float) -> dict:
        boundary = now - now % (BAR_MINUTES * 60)
        err = None
        cached = self._bars.get(symbol)
        bars = cached[1] if cached else []
        if cached is None or cached[0] < boundary:
            try:
                bars = (self._cb()[0] if _is_crypto(symbol) else self._sb())(symbol)
                self._bars[symbol] = (boundary, bars)
            except Exception as e:   # keep what we had; the chart says so
                err = str(e)[:120]
        pts = [[int(b.ts.timestamp()) + BAR_MINUTES * 60, round(b.close, 10)] for b in bars]
        last = None
        if _is_crypto(symbol):
            got = self._last.get(symbol)
            if got is None or now - got[0] >= LAST_TTL:
                try:
                    p = self._cb()[1](symbol)
                    if p == p:   # not NaN
                        self._last[symbol] = (now, p)
                except Exception as e:
                    err = err or str(e)[:120]
            got = self._last.get(symbol)
            if got:
                last = got[1]
                if not pts or int(now) > pts[-1][0]:
                    pts.append([int(now), round(last, 10)])
        if last is None and pts:
            last = pts[-1][1]
        first = pts[0][1] if pts else None
        return {"symbol": symbol, "points": pts, "last": last,
                "change_pct": round((last / first - 1) * 100, 2) if last and first else None,
                "error": err}

    def get(self) -> dict:
        """Thread-safe; one fetch round at a time, the rest wait for (and share) its cache."""
        with self._lock:
            now = self.clock()
            syms = self.symbols()
            series = list(self._pool.map(lambda s: self._series(s, now), syms))
        return {"generated": datetime.fromtimestamp(now, timezone.utc).isoformat(),
                "bar_minutes": BAR_MINUTES, "series": series}
