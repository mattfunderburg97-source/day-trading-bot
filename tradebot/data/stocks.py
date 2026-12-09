"""Stock bars via yfinance (optional, free, delayed ~15 min). Good enough for paper scanning.

Swap for Webull market data once you have a data subscription.
"""
from __future__ import annotations

from datetime import timezone

from ..models import Bar


def stock_bars(symbol: str, minutes: int = 5, days: int = 5) -> list[Bar]:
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
