import csv
from datetime import datetime, timedelta, timezone

from tradebot.cli import main


def test_journal_add_and_stats(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TRADEBOT_JOURNAL", str(tmp_path / "j.db"))
    assert main(["journal", "add", "--asset", "stock", "--symbol", "AAPL", "--setup", "A: ORB", "--entry", "40",
                 "--stop", "39.6", "--exit", "40.8", "--qty", "62"]) == 0
    assert "+2.00R" in capsys.readouterr().out
    main(["journal", "stats"])
    out = capsys.readouterr().out
    assert "A: ORB" in out and "ALL" in out
    main(["status"])
    assert "webull" in capsys.readouterr().out


def test_backtest_runs_on_csv(tmp_path, capsys):
    path = tmp_path / "bars.csv"
    start = datetime(2026, 12, 1, tzinfo=timezone.utc)
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["ts", "open", "high", "low", "close", "volume"])
        p = 100.0
        for i in range(1200):
            p += 0.05 if (i // 40) % 3 else -0.07
            w.writerow([(start + timedelta(minutes=5 * i)).isoformat(), p - 0.05, p + 0.2, p - 0.2, p + 0.05, 100])
    assert main(["backtest", str(path), "--symbol", "ETH-USD", "--asset", "crypto"]) == 0
    out = capsys.readouterr().out
    assert "setup" in out or "no closed trades" in out
