"""Stock bars for paper scanning.

Primary: yfinance (free, delayed ~15 min). Yahoo sometimes refuses requests for a while
("possibly delisted; no price data found"); then, if Alpaca keys are set, fall back to
Alpaca's free IEX bars (real-time prices, partial volume) so the scanner is not blind.

Swap for Webull market data once you have a data subscription.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone

from ..indicators import ET
from ..models import Bar

REGULAR_OPEN, REGULAR_CLOSE = time(9, 30), time(16, 0)


def _yahoo_bars(symbol: str, minutes: int, days: int) -> list[Bar]:
    try:
        import yfinance as yf
    except ImportError as e:  # pragma: no cover
        raise RuntimeError("Install stock data support: pip install 'tradebot[stocks]'") from e
    df = yf.Ticker(symbol).history(period=f"{days}d", interval=f"{minutes}m", prepost=False)
    out = []
    for ts, r in df.iterrows():
        out.append(Bar(ts.to_pydatetime().astimezone(timezone.utc), float(r["Open"]), float(r["High"]),
                       float(r["Low"]), float(r["Close"]), float(r["Volume"])))
    return out[:-1]  # drop the forming bar


def _alpaca_bars(symbol: str, minutes: int, days: int, client=None) -> list[Bar]:
    from ..alpaca import AlpacaClient
    if client is None:
        if not AlpacaClient.configured():
            return []
        client = AlpacaClient()
    now = datetime.now(timezone.utc)
    out = []
    for b in client.stock_intraday_bars(symbol, minutes, days):
        ts = datetime.fromisoformat(b["t"].replace("Z", "+00:00"))
        if ts + timedelta(minutes=minutes) > now:
            continue  # still forming
        if not (REGULAR_OPEN <= ts.astimezone(ET).time() < REGULAR_CLOSE):
            continue  # regular session only, like yfinance prepost=False
        out.append(Bar(ts, float(b["o"]), float(b["h"]), float(b["l"]), float(b["c"]), float(b["v"])))
    return out


def stock_bars(symbol: str, minutes: int = 5, days: int = 5, alpaca_client=None) -> list[Bar]:
    try:
        bars = _yahoo_bars(symbol, minutes, days)
    except RuntimeError:
        raise
    except Exception:
        bars = []
    if bars:
        return bars
    return _alpaca_bars(symbol, minutes, days, alpaca_client)


def _yahoo_many(symbols: list[str], minutes: int, days: int) -> dict[str, list[Bar]]:
    import yfinance as yf
    df = yf.download(symbols, period=f"{days}d", interval=f"{minutes}m", prepost=False, group_by="ticker",
                     threads=True, progress=False, auto_adjust=False)
    out: dict[str, list[Bar]] = {}
    if df is None or df.empty:
        return out
    for sym in symbols:
        try:
            sub = df[sym] if len(symbols) > 1 else df
        except KeyError:
            continue
        sub = sub.dropna(how="any")
        bars = [Bar(ts.to_pydatetime().astimezone(timezone.utc), float(r["Open"]), float(r["High"]),
                    float(r["Low"]), float(r["Close"]), float(r["Volume"])) for ts, r in sub.iterrows()]
        if bars:
            out[sym] = bars[:-1]   # drop the forming bar
    return out


def stock_bars_many(symbols: list[str], minutes: int = 5, days: int = 5, alpaca_client=None) -> dict[str, list[Bar]]:
    """One Yahoo request for the whole list (gentler on rate limits than one per symbol);
    any symbol Yahoo misses falls back to Alpaca IEX bars."""
    try:
        out = _yahoo_many(list(symbols), minutes, days)
    except Exception:
        out = {}
    for sym in symbols:
        if not out.get(sym):
            try:
                out[sym] = _alpaca_bars(sym, minutes, days, alpaca_client)
            except Exception:
                out[sym] = []
    return out
