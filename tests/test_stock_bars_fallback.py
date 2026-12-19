from datetime import datetime, timedelta, timezone

from tradebot.data import stocks


class FakeAlpaca:
    def __init__(self, bars):
        self.bars = bars

    def stock_intraday_bars(self, symbol, minutes, days):
        return self.bars


def _bar(ts):
    return {"t": ts.isoformat().replace("+00:00", "Z"), "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 100}


def test_falls_back_to_alpaca_when_yahoo_is_empty(monkeypatch):
    monkeypatch.setattr(stocks, "_yahoo_bars", lambda *a: [])
    regular = datetime(2026, 12, 17, 15, 0, tzinfo=timezone.utc)      # 10:00 ET
    premarket = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)    # 07:00 ET
    forming = datetime.now(timezone.utc) - timedelta(minutes=1)
    out = stocks.stock_bars("SPY", alpaca_client=FakeAlpaca([_bar(premarket), _bar(regular), _bar(forming)]))
    assert [b.ts for b in out] == [regular]
    assert out[0].close == 1.5


def test_falls_back_when_yahoo_raises(monkeypatch):
    def boom(*a):
        raise ValueError("yahoo said no")
    monkeypatch.setattr(stocks, "_yahoo_bars", boom)
    regular = datetime(2026, 12, 17, 15, 0, tzinfo=timezone.utc)
    assert len(stocks.stock_bars("SPY", alpaca_client=FakeAlpaca([_bar(regular)]))) == 1


def test_uses_yahoo_when_it_works(monkeypatch):
    sentinel = [object()]
    monkeypatch.setattr(stocks, "_yahoo_bars", lambda *a: sentinel)
    assert stocks.stock_bars("SPY", alpaca_client=FakeAlpaca([])) is sentinel
