"""Market scout: watch-only movers, news, futures and smart-money views (offline fakes)."""
from datetime import datetime, timezone

from tradebot.scout import (Mover, Report, Scout, StockSource, Watch, crypto_movers, futures_context,
                            score_stock, session_fraction, smart_money, to_html, to_text,
                            tradingview_watchlist, write_outputs)
from test_copytrade import FakeHL

UTC = timezone.utc
NOW = datetime(2026, 12, 21, 16, 45, tzinfo=UTC)   # 11:45 ET Monday, 1/3 of the session gone


class FakeAlpaca:
    base_url = "https://paper-api.alpaca.markets"
    feed = "iex"

    def __init__(self, news=None, fail_news=False):
        self.calls = []
        self._news, self.fail_news = news or [], fail_news

    def _request(self, host, path, params=None):
        self.calls.append(path)
        if path.endswith("/movers"):
            return {"gainers": [{"symbol": "ABCD", "percent_change": 40.0}, {"symbol": "WXYZW", "percent_change": 90}],
                    "losers": [{"symbol": "LOSE", "percent_change": -12.0}]}
        if path.endswith("/most-actives"):
            return {"most_actives": [{"symbol": "NVDA", "volume": 1e8}, {"symbol": "PENY", "volume": 9e7}]}
        if path == "/v2/stocks/snapshots":
            day = lambda o, c, v: {"t": "2026-12-21T05:00:00Z", "o": o, "c": c, "v": v}
            prev = lambda c, v: {"t": "2026-12-18T05:00:00Z", "c": c, "v": v}
            return {
                "ABCD": {"latestTrade": {"p": 14.0}, "dailyBar": day(12.0, 14.0, 3_000_000), "prevDailyBar": prev(10.0, 1_000_000)},
                "LOSE": {"latestTrade": {"p": 44.0}, "dailyBar": day(49.0, 44.0, 200_000), "prevDailyBar": prev(50.0, 600_000)},
                "NVDA": {"latestTrade": {"p": 180.0}, "dailyBar": day(178.0, 180.0, 900_000), "prevDailyBar": prev(178.0, 2_700_000)},
                "PENY": {"latestTrade": {"p": 0.5}, "dailyBar": day(0.4, 0.5, 9e6), "prevDailyBar": prev(0.4, 1e6)},
            }
        if path == "/v1beta1/news":
            if self.fail_news:
                raise RuntimeError("HTTP 403")
            return {"news": self._news}
        if path == "/v2/assets":
            return [{"symbol": "ABCD", "exchange": "NASDAQ"}, {"symbol": "LOSE", "exchange": "NYSE"},
                    {"symbol": "NVDA", "exchange": "NASDAQ"}]
        raise AssertionError(path)


NEWS = [{"created_at": "2026-12-21T12:01:00Z", "headline": "ABCD wins FDA approval", "source": "benzinga",
         "url": "https://example.com/a", "symbols": ["ABCD"]},
        {"created_at": "2026-12-21T11:00:00Z", "headline": "Crypto rally <b>", "source": "benzinga",
         "url": "https://example.com/b", "symbols": ["SOLUSD"]}]

PRODUCTS = {"products": [
    {"product_id": "SOL-USD", "base_currency_id": "SOL", "quote_currency_id": "USD", "status": "online", "price": "210",
     "price_percentage_change_24h": "9.5", "approximate_quote_24h_volume": "400000000", "volume_percentage_change_24h": "120"},
    {"product_id": "BTC-USD", "base_currency_id": "BTC", "quote_currency_id": "USD", "status": "online", "price": "95000",
     "price_percentage_change_24h": "-1.2", "approximate_quote_24h_volume": "900000000", "volume_percentage_change_24h": "-5"},
    {"product_id": "THIN-USD", "base_currency_id": "THIN", "quote_currency_id": "USD", "status": "online", "price": "1",
     "price_percentage_change_24h": "60", "approximate_quote_24h_volume": "20000"},
    {"product_id": "USDT-USD", "base_currency_id": "USDT", "quote_currency_id": "USD", "status": "online", "price": "1",
     "price_percentage_change_24h": "0.1", "approximate_quote_24h_volume": "1e9"},
    {"product_id": "ETH-EUR", "base_currency_id": "ETH", "quote_currency_id": "EUR", "status": "online", "price": "3000",
     "price_percentage_change_24h": "30", "approximate_quote_24h_volume": "1e9"},
]}


def _board(addr, pnl):
    return {"ethAddress": addr, "accountValue": "1000000",
            "windowPerformances": [["allTime", {"pnl": str(pnl), "vlm": "0"}], ["month", {"pnl": "10", "vlm": "5000000"}],
                                   ["week", {"pnl": "1", "vlm": "0"}]]}


A, B = "0x" + "a" * 40, "0x" + "b" * 40


def _scout(**kw):
    hl = FakeHL({A: [{"SOL": (100, 50_000), "BTC": (-1, 95_000)}], B: [{"SOL": (50, 30_000), "PUMP": (9, 20_000)}]},
                board=[_board(A, 5e6), _board(B, 3e6)])
    return Scout(StockSource(FakeAlpaca(news=NEWS, **kw)), crypto_fetch=lambda url: PRODUCTS, hl=hl,
                 futures_download=lambda sym: [100.0, 101.0])


def test_session_fraction():
    assert abs(session_fraction(NOW) - (2.25 / 6.5)) < 1e-9
    assert session_fraction(datetime(2026, 12, 21, 13, 0, tzinfo=UTC)) is None    # 8:00 ET, pre-market
    assert session_fraction(datetime(2026, 12, 19, 16, 45, tzinfo=UTC)) is None    # Saturday


def test_stock_scan_ranks_movers_with_reasons_news_and_exchanges():
    r = _scout().scan("stocks", now=NOW)
    syms = [m.symbol for m in r.stocks]
    assert "WXYZW" not in syms          # warrant symbol dropped
    assert "PENY" not in syms           # under the $2 floor
    assert syms[0] == "ABCD"            # +40%, gap, 8.7x volume pace, a headline
    abcd = r.stocks[0]
    assert round(abcd.change_pct) == 40 and round(abcd.gap_pct) == 20
    assert abcd.rvol > 8
    assert abcd.news[0].headline == "ABCD wins FDA approval"
    assert any("headline" in x for x in abcd.reasons) and any("volume" in x for x in abcd.reasons)
    assert abcd.tv == "NASDAQ:ABCD" and r.stocks[syms.index("LOSE")].tv == "NYSE:LOSE"
    lose = r.stocks[syms.index("LOSE")]
    assert lose.change_pct < 0 and "no headline found: check why before trading it" in lose.reasons


def test_news_failure_is_a_note_not_a_crash():
    r = _scout(fail_news=True).scan("stocks", now=NOW)
    assert r.stocks and any("news unavailable" in n for n in r.notes)


def test_no_alpaca_keys_skips_stocks_with_a_note():
    r = Scout(None, crypto_fetch=lambda u: PRODUCTS, hl=FakeHL({}, board=[]),
              futures_download=lambda s: [1, 1]).scan("all", now=NOW)
    assert not r.stocks and any("APCA_API_KEY_ID" in n for n in r.notes)
    assert r.crypto


def test_crypto_movers_filter_thin_stable_and_non_usd():
    movers, tradable = crypto_movers(lambda url: PRODUCTS)
    assert [m.symbol for m in movers] == ["SOL-USD", "BTC-USD"]
    assert movers[0].tv == "COINBASE:SOLUSD"
    assert any("volume +120%" in x for x in movers[0].reasons)
    assert "THIN-USD" in tradable and "USDT-USD" not in tradable and "ETH-EUR" not in tradable


def test_smart_money_counts_leaders_and_marks_coinbase_coins():
    r = _scout().scan("crypto", now=NOW)
    by = {a["coin"]: a for a in r.smart_money}
    assert by["SOL"]["longs"] == 2 and by["SOL"]["lean"] == "long" and by["SOL"]["on_coinbase"]
    assert by["BTC"]["shorts"] == 1 and by["BTC"]["lean"] == "short"
    assert not by["PUMP"]["on_coinbase"]
    sol = next(m for m in r.crypto if m.symbol == "SOL-USD")
    assert sol.smart == "2 long / 0 short"
    assert sol.news and sol.news[0].headline.startswith("Crypto rally")   # Alpaca tags it SOLUSD


def test_futures_context_and_missing_yfinance():
    rows, note = futures_context(lambda s: [100.0, 102.0])
    assert note is None and round(rows[0]["change_pct"], 6) == 2.0 and rows[0]["tv"] == "CME_MINI:ES1!"
    rows, note = futures_context(lambda s: (_ for _ in ()).throw(OSError("down")))
    assert rows == [] and "unavailable" in note


def test_outputs_text_html_tradingview(tmp_path):
    r = _scout().scan("all", now=NOW)
    text = to_text(r)
    assert "STOCKS IN PLAY" in text and "SMART MONEY" in text and "ABCD wins FDA approval" in text
    page = to_html(r)
    assert "Crypto rally &lt;b&gt;" in page and "<b>\"" not in page      # headlines are escaped
    assert "https://www.tradingview.com/chart/?symbol=NASDAQ:ABCD" in page
    wl = tradingview_watchlist(r)
    assert wl.startswith("###STOCKS IN PLAY,NASDAQ:ABCD") and "###CRYPTO MOVERS,COINBASE:SOLUSD" in wl
    assert "###FUTURES,CME_MINI:ES1!" in wl
    paths = write_outputs(r, tmp_path)
    assert paths["html"].read_text().startswith("<!doctype html>") and '"stocks"' in paths["json"].read_text()


def test_watch_alerts_only_newcomers_after_the_baseline():
    sent = []
    w = Watch(sent.append, alert_top=3, min_score=10)

    def rep(*syms, day=21):
        r = Report(datetime(2026, 12, day, 16, 0, tzinfo=UTC))
        for s in syms:
            m = Mover(s, "stock", 10.0, 15.0)
            score_stock(m)
            r.stocks.append(m)
        return r

    assert [m.symbol for m in w.check(rep("AAA", "BBB"))] == ["AAA", "BBB"] and sent == []   # baseline
    assert w.check(rep("AAA", "BBB")) == [] and sent == []
    assert [m.symbol for m in w.check(rep("AAA", "CCC"))] == ["CCC"] and "CCC" in sent[-1]
    w.check(rep("AAA", day=22))           # new day: new baseline, no alert
    assert len(sent) == 1


def test_webhook_serves_scout_page():
    import queue
    import urllib.request

    from tradebot.webhook import WebhookServer
    pages = [None]
    srv = WebhookServer("127.0.0.1", 0, "x" * 16, queue.Queue(), lambda: {"ok": True},
                        page_fn=lambda: "dash", scout_fn=lambda: pages[0])
    srv.start()
    try:
        url = f"http://127.0.0.1:{srv.port}/scout"
        try:
            urllib.request.urlopen(url)
            assert False, "expected 404"
        except urllib.error.HTTPError as e:
            assert e.code == 404 and b"tradebot scout" in e.read()
        pages[0] = "<html>scout</html>"
        assert urllib.request.urlopen(url).read() == b"<html>scout</html>"
    finally:
        srv.stop()


def test_cli_scout_once(tmp_path, monkeypatch, capsys):
    from tradebot import cli, scout
    monkeypatch.setattr(scout.Scout, "from_env", classmethod(lambda cls, top=15: _scout()))
    assert cli.main(["scout", "--out", str(tmp_path), "--no-news"]) == 0
    out = capsys.readouterr().out
    assert "Market scout" in out and (tmp_path / "scout_tradingview.txt").exists()
