"""Wires config -> objects. Kept separate from the CLI so tests can build a bot easily."""
from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path

import yaml

from .brokers.live_stubs import CoinbaseBroker, WebullBroker
from .brokers.paper import PaperBroker
from .data import CoinbaseFeed, FMPFeed, RoutedFeed, SimulatedFeed
from .guards import PriceGuard
from .notify import Notifier
from .engine import Engine
from .journal import Journal
from .models import AssetClass, Instrument
from .risk import RiskLimits, RiskManager
from .strategies.sma_cross import SmaCross
from .strategies.target_weight import TargetWeight

STRATEGIES = {"sma_cross": SmaCross, "target_weight": TargetWeight}
LIVE_BROKERS = {"webull": WebullBroker, "coinbase": CoinbaseBroker}


def load_env(path: str | Path = ".env") -> None:
    """Minimal .env loader (KEY=VALUE lines) so we don't need another dependency."""
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def load_config(path: str | Path) -> dict:
    with open(path) as fh:
        cfg = yaml.safe_load(fh)
    if cfg.get("mode") != "paper" and os.environ.get("I_UNDERSTAND_LIVE_TRADING") != "yes":
        raise SystemExit("Refusing to start: mode is not 'paper'. Live trading requires "
                         "I_UNDERSTAND_LIVE_TRADING=yes in the environment.")
    return cfg


def build_instruments(cfg: dict) -> list[Instrument]:
    out, seen = [], set()
    for i in cfg["instruments"]:
        sym = i["symbol"].upper()
        if sym in seen:
            raise ValueError(f"duplicate instrument {sym}")
        seen.add(sym)
        out.append(Instrument(symbol=sym, asset_class=AssetClass(i["asset_class"]),
                              multiplier=float(i.get("multiplier", 1)),
                              qty_step=float(i.get("qty_step", 1)),
                              margin_per_contract=float(i.get("margin_per_contract", 0))))
    return out


def build_engine(cfg: dict, run_id: str | None = None, journal_path: str | None = None,
                 seed: int | None = 42, force_sim: bool = False, state_path: str | None = "") -> Engine:
    instruments = build_instruments(cfg)
    by_sym = {i.symbol: i for i in instruments}
    sizes = {i["symbol"].upper(): float(i["qty"]) for i in cfg["instruments"] if "qty" in i}

    broker_name = cfg.get("broker", "paper")
    if broker_name == "paper":
        broker = PaperBroker(starting_cash=cfg["starting_cash"], slippage_bps=cfg.get("slippage_bps", 5),
                             allow_short={AssetClass(a) for a in cfg.get("allow_short", ["future"])})
    else:
        broker = LIVE_BROKERS[broker_name]()  # raises until implemented

    # Simulated volatility per 5-minute tick, roughly realistic by asset class (override with sim_vol).
    default_vol = {"crypto": 0.0015, "stock": 0.0007, "option": 0.004, "future": 0.0006}
    sim = SimulatedFeed({i["symbol"].upper(): float(i["start_price"]) for i in cfg["instruments"]},
                        vol_per_tick={i["symbol"].upper(): float(i.get("sim_vol", default_vol[i["asset_class"]]))
                                      for i in cfg["instruments"]}, seed=seed)
    sources = {i["symbol"].upper(): i.get("source", "sim") for i in cfg["instruments"]}
    if force_sim:
        sources = {k: "sim" for k in sources}
    live_feeds = {}
    if "coinbase" in sources.values():
        live_feeds["coinbase"] = CoinbaseFeed()
    if "fmp" in sources.values():
        live_feeds["fmp"] = FMPFeed(os.environ.get("FMP_API_KEY", ""))
    feed = RoutedFeed({s: live_feeds[src] for s, src in sources.items() if src != "sim"}, sim)
    run_id = run_id or datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    journal = Journal(journal_path or cfg.get("journal_path", "data/journal.db"), run_id)
    risk = RiskManager(RiskLimits(**cfg.get("risk", {})))

    strategies = []
    for s in cfg.get("strategies", []):
        if not s.get("enabled", True):
            continue
        insts = [by_sym[x.upper()] for x in s["symbols"]]
        kind = s.get("type", s["name"])
        if kind == "target_weight":
            strat = TargetWeight(insts, name=s["name"], **s.get("params", {}))
        else:
            strat = STRATEGIES[kind](insts, qty=sizes, allow_short=tuple(cfg.get("allow_short", ["future"])),
                                     **s.get("params", {}))
            strat.name = s["name"]
        strategies.append(strat)
    names = [s.name for s in strategies]
    if len(names) != len(set(names)):
        raise ValueError(f"strategy names must be unique: {names}")

    g = cfg.get("data_guard", {})
    return Engine(instruments, broker, feed, journal, risk, strategies, default_qty=sizes,
                  heartbeat_path=cfg.get("heartbeat_path"),
                  state_path=cfg.get("state_path") if state_path == "" else state_path,
                  guard=PriceGuard(g.get("max_jump", 0.20), g.get("confirm_ticks", 3), g.get("max_stale_seconds", 600)),
                  notifier=Notifier(os.environ.get("NOTIFY_URL", "")))
