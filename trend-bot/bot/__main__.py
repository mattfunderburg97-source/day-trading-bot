"""Command line.

  python -m bot run                 # paper trade in real time, 24/7, dashboard at http://127.0.0.1:8787
  python -m bot sim --days 5        # fast-forward a simulated week and write a report
  python -m bot report --run <id>   # rebuild the HTML report for a past run
  python -m bot export --run <id>   # dump a run's orders/fills/equity/events to CSV
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .app import build_engine, load_config, load_env
from .journal import Journal
from .report import build_dashboard
from .webhook import BotServer


def cmd_run(cfg: dict) -> None:
    engine = build_engine(cfg, seed=None)
    wh = cfg.get("webhook", {})
    server = None
    if wh.get("enabled"):
        secret = os.environ.get("WEBHOOK_SECRET", "")
        if len(secret) < 16:
            print("WEBHOOK_SECRET missing or shorter than 16 chars: webhook will reject all alerts.")
        server = BotServer(
            wh.get("host", "127.0.0.1"), int(wh.get("port", 8787)), secret, set(engine.instruments),
            engine.signals, engine.status,
            lambda: build_dashboard(engine.journal, cfg["starting_cash"], engine.status()),
            lambda msg, lvl: engine.journal.log_event(datetime.now(timezone.utc), msg, lvl),
            max_per_minute=int(wh.get("max_per_minute", 30)))
        server.start()
        print(f"Dashboard: http://{wh.get('host', '127.0.0.1')}:{wh.get('port', 8787)}/  "
              f"Webhook: POST /webhook  Health: /health")
    print(f"Run id {engine.journal.run_id}. Paper trading. Ctrl+C to stop.")
    try:
        engine.run_forever(cfg.get("loop_interval_seconds", 60))
    finally:
        if server:
            server.stop()
        engine.journal.close()


def cmd_sim(cfg: dict, days: float, minutes: int, out: str, seed: int) -> None:
    engine = build_engine(cfg, run_id=f"sim-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}", seed=seed,
                          force_sim=True, state_path=None)
    # Start on a Monday 00:00 ET-ish so every market gets sessions in the window.
    today = datetime.now(timezone.utc).replace(hour=5, minute=0, second=0, microsecond=0)
    start = today - timedelta(days=today.weekday() + 7)
    steps = int(days * 24 * 60 / minutes)
    engine.run_simulation(start, steps, minutes)
    html = build_dashboard(engine.journal, cfg["starting_cash"], engine.status(), "Trading Bot — paper simulation")
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(html)
    s = engine.status()
    print(f"run {engine.journal.run_id}: equity {s['equity']:,.2f}  ticks {s['ticks']}  errors {s['errors']}  "
          f"halted {s['halted']}\nreport -> {out}")


def main(argv: list[str] | None = None) -> None:
    load_env()
    p = argparse.ArgumentParser(prog="bot")
    p.add_argument("--config", default="config.yaml")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run")
    s = sub.add_parser("sim")
    s.add_argument("--days", type=float, default=7)
    s.add_argument("--minutes", type=int, default=5, help="simulated minutes per tick")
    s.add_argument("--seed", type=int, default=7)
    s.add_argument("--out", default="data/report.html")
    r = sub.add_parser("report")
    r.add_argument("--run", required=True)
    r.add_argument("--out", default="data/report.html")
    e = sub.add_parser("export")
    e.add_argument("--run", required=True)
    e.add_argument("--out", default="data/export")
    a = p.parse_args(argv)

    cfg = load_config(a.config)
    if a.cmd == "run":
        cmd_run(cfg)
    elif a.cmd == "sim":
        cmd_sim(cfg, a.days, a.minutes, a.out, a.seed)
    elif a.cmd == "report":
        j = Journal(cfg.get("journal_path", "data/journal.db"), a.run)
        Path(a.out).write_text(build_dashboard(j, cfg["starting_cash"]))
        print(f"report -> {a.out}")
    elif a.cmd == "export":
        j = Journal(cfg.get("journal_path", "data/journal.db"), a.run)
        for path in j.export_csv(a.out):
            print(path)


if __name__ == "__main__":
    sys.exit(main())
