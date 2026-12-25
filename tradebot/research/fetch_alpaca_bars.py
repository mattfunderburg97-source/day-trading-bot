"""Download years of 5-minute stock bars from Alpaca for the day-trade backtest.

    python -m tradebot.research.fetch_alpaca_bars SPY --start 2019-01-01 --out data/SPY_5m.json.gz

Uses the paper keys in .env (read-only market-data calls). Tries the full-market SIP feed first
(free plans may read SIP history older than 15 minutes) and falls back to IEX. Writes a gzipped
JSON list of [epoch_utc_bar_open, open, high, low, close, volume], regular session only,
split/dividend adjusted unless --adjustment raw. Prints only counts, never keys.
"""
from __future__ import annotations

import argparse
import gzip
import json
import urllib.parse
from datetime import datetime, timezone

from ..alpaca import DATA_HOST, AlpacaClient
from ..config import load_dotenv
from ..indicators import to_et_hm


def fetch(client: AlpacaClient, symbol: str, start: str, end: str | None, minutes: int, feed: str,
          adjustment: str = "all") -> list[list]:
    params = {"timeframe": f"{minutes}Min", "start": start, "adjustment": adjustment, "feed": feed, "limit": 10000}
    if end:
        params["end"] = end
    rows, token, pages = [], None, 0
    while True:
        if token:
            params["page_token"] = token
        data = client._request(DATA_HOST, f"/v2/stocks/{urllib.parse.quote(symbol)}/bars", params)
        for b in data.get("bars") or []:
            ts = datetime.fromisoformat(b["t"].replace("Z", "+00:00"))
            if "09:30" <= to_et_hm(ts) < "16:00":
                rows.append([int(ts.timestamp()), float(b["o"]), float(b["h"]), float(b["l"]), float(b["c"]), float(b["v"])])
        token = data.get("next_page_token")
        pages += 1
        if pages % 20 == 0:
            print(f"  {pages} pages, {len(rows)} bars so far")
        if not token:
            break
    return rows


def main(argv=None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("symbol")
    ap.add_argument("--start", default="2019-01-01")
    ap.add_argument("--end")
    ap.add_argument("--minutes", type=int, default=5)
    ap.add_argument("--adjustment", choices=["all", "split", "raw"], default="all")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    load_dotenv()
    client = AlpacaClient()
    rows = None
    for feed in ("sip", "iex"):
        try:
            rows = fetch(client, a.symbol, a.start, a.end, a.minutes, feed, a.adjustment)
            print(f"feed {feed}: {len(rows)} bars")
            break
        except RuntimeError as e:
            print(f"feed {feed} refused: {str(e)[:160]}")
    if not rows:
        raise SystemExit("no bars downloaded")
    rows.sort()
    opener = gzip.open if a.out.endswith(".gz") else open
    with opener(a.out, "wt") as fh:
        json.dump(rows, fh)
    first = datetime.fromtimestamp(rows[0][0], timezone.utc).date()
    last = datetime.fromtimestamp(rows[-1][0], timezone.utc).date()
    print(f"wrote {a.out}: {len(rows)} bars, {first} .. {last}")


if __name__ == "__main__":
    main()
