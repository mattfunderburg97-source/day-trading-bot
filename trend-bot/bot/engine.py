"""The main loop. One tick = read prices -> fill resting orders -> risk update -> strategies
-> webhook signals -> journal. Any exception inside a tick is logged and the loop keeps going."""
from __future__ import annotations

import json
import queue
import signal
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .brokers.base import Broker
from .data import PriceFeed
from .guards import PriceGuard
from .journal import Journal
from .notify import Notifier
from .market_hours import is_market_open
from .models import Instrument, Order, OrderStatus, OrderType, Side
from .risk import RiskManager
from .strategies.base import Strategy
from .webhook import Signal


class Engine:
    def __init__(self, instruments: list[Instrument], broker: Broker, feed: PriceFeed,
                 journal: Journal, risk: RiskManager, strategies: list[Strategy],
                 default_qty: dict[str, float] | None = None, equity_every: int = 1,
                 heartbeat_path: str | Path | None = None, state_path: str | Path | None = None,
                 guard: PriceGuard | None = None, notifier: Notifier | None = None):
        self.instruments = {i.symbol: i for i in instruments}
        self.broker, self.feed, self.journal, self.risk = broker, feed, journal, risk
        self.strategies = strategies
        self.default_qty = default_qty or {}
        self.equity_every = max(1, equity_every)
        self.heartbeat_path = Path(heartbeat_path) if heartbeat_path else None
        self.signals: queue.Queue[Signal] = queue.Queue()
        self.ticks = 0
        self.errors = 0
        self.last_tick: datetime | None = None
        self.state_path = Path(state_path) if state_path else None
        self.guard = guard or PriceGuard()
        self.notifier = notifier or Notifier("")
        self._data_issues: dict[str, str] = {}     # symbol -> current problem (logged once)
        self._was_open: dict[str, bool] = {}
        self._tick_prices: dict[str, float] = {}
        self._stop = False

    # ---------- alerts / state ----------
    def alert(self, now: datetime, msg: str, level: str = "WARN", key: str | None = None) -> None:
        self.journal.log_event(now, msg, level)
        if level in ("WARN", "ERROR"):
            self.notifier.send(f"[{level}] {msg}", key=key)

    def save_state(self) -> None:
        if not self.state_path:
            return
        state = {"saved_at": self.last_tick, "ticks": self.ticks, "risk": self.risk.to_state(),
                 "strategies": {s.name: s.state() for s in self.strategies if hasattr(s, "state")}}
        if hasattr(self.broker, "to_state"):
            state["broker"] = self.broker.to_state()
        tmp = self.state_path.with_suffix(".tmp")
        tmp.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(state, default=str))
        tmp.replace(self.state_path)          # atomic: a crash mid-write never corrupts the state file

    def restore_state(self, now: datetime) -> bool:
        if not self.state_path or not self.state_path.exists():
            return False
        try:
            state = json.loads(self.state_path.read_text())
        except (OSError, json.JSONDecodeError) as e:
            self.alert(now, f"state file unreadable, starting fresh: {e!r}", "ERROR")
            return False
        if "broker" in state and hasattr(self.broker, "load_state"):
            for w in self.broker.load_state(state["broker"], self.instruments):
                self.alert(now, w, "WARN")
        self.risk.load_state(state.get("risk", {}))
        for s in self.strategies:
            if hasattr(s, "load_state") and s.name in state.get("strategies", {}):
                s.load_state(state["strategies"][s.name])
        self.journal.log_event(now, f"restored state from {state.get('saved_at')}: equity "
                                    f"{self.broker.equity():,.2f}, positions "
                                    f"{ {p.instrument.symbol: p.qty for p in self.broker.positions()} }")
        if self.risk.halted_drawdown:
            self.alert(now, "Bot restarted while drawdown halt is active: still halted until manual reset.", "WARN")
        return True

    def _data_issue(self, now: datetime, sym: str, problem: str) -> None:
        cat = " ".join(problem.split()[:2]) if problem else ""
        if problem and self._data_issues.get(sym) != cat:
            self.alert(now, f"data problem {sym}: {problem}", "WARN", key=f"data:{sym}")
            self._data_issues[sym] = cat
        elif not problem and sym in self._data_issues:
            self.journal.log_event(now, f"data for {sym} is healthy again")
            del self._data_issues[sym]

    # ---------- order path ----------
    def submit(self, order: Order, now: datetime) -> None:
        # Only prices validated THIS tick are tradeable. A frozen, missing or unconfirmed price
        # blocks every order path (strategies AND webhooks) instead of filling at a stale number.
        price = self._tick_prices.get(order.instrument.symbol)
        order.created_at = now
        if price is None:
            ok, why = False, "no fresh validated price this tick (data problem)"
        else:
            ok, why = self.risk.check(order, self.broker, price, now)
        if not ok:
            order.status, order.reject_reason = OrderStatus.REJECTED, f"risk: {why}"
            self.journal.log_order(order, now)
            return
        fills = self.broker.submit(order, price, now)
        self.journal.log_order(order, now)
        for f in fills:
            self.journal.log_fill(f)

    def _signal_to_orders(self, sig: Signal) -> list[Order]:
        inst = self.instruments[sig.symbol]
        pos = self.broker.position(sig.symbol)
        cur = pos.qty if pos else 0.0
        kw = dict(instrument=inst, strategy=f"webhook:{sig.source}", reason=f"{sig.source} alert")
        if sig.action == "close":
            if cur == 0:
                return []
            return [Order(side=Side.SELL if cur > 0 else Side.BUY, qty=abs(cur), **kw)]
        qty = sig.qty or self.default_qty.get(sig.symbol, inst.qty_step)
        side = Side.BUY if sig.action == "buy" else Side.SELL
        if sig.order_type == "limit":
            return [Order(side=side, qty=qty, order_type=OrderType.LIMIT, limit_price=sig.price, **kw)]
        return [Order(side=side, qty=qty, **kw)]

    # ---------- one tick ----------
    def step(self, now: datetime) -> None:
        self.ticks += 1
        self.last_tick = now

        # 1. prices (validated) + resting orders
        prices: dict[str, float] = {}
        self._tick_prices = prices
        for sym, inst in self.instruments.items():
            is_open = is_market_open(inst.asset_class, now)
            if is_open and not self._was_open.get(sym, False):
                self.guard.mark_session_start(sym, now)
            self._was_open[sym] = is_open
            try:
                raw = self.feed.price(inst)
            except Exception as e:
                self._data_issue(now, sym, f"feed error {e!r}")
                continue
            if raw is None:
                self._data_issue(now, sym, "no price from feed") if is_open else None
                continue
            px, problem = self.guard.check(sym, raw, now)
            if px is None:
                self._data_issue(now, sym, problem)
                continue
            if is_open and self.guard.is_stale(sym, now):
                self._data_issue(now, sym, f"price unchanged for over {self.guard.max_stale_seconds:.0f}s (feed frozen?)")
                continue
            self._data_issue(now, sym, "")
            prices[sym] = px
            for f in self.broker.on_price(inst, px, now, is_open):
                self.journal.log_fill(f)

        # 2. risk state
        for msg in self.risk.update_equity(self.broker.equity(), now):
            if "HALT" in msg:
                self.alert(now, msg, "WARN")
            else:
                self.journal.log_event(now, msg)
            if "HALT" in msg:
                n = self.broker.cancel_all()
                if n:
                    self.journal.log_event(now, f"cancelled {n} resting orders after halt", "WARN")

        # 3. strategies
        for strat in self.strategies:
            for inst in strat.instruments:
                px = prices.get(inst.symbol)
                if px is None or not is_market_open(inst.asset_class, now):
                    continue
                try:
                    orders = strat.on_bar(inst, px, now, self.broker.position(inst.symbol))
                except Exception as e:
                    self.alert(now, f"strategy {strat.name} failed on {inst.symbol}: {e!r}", "ERROR",
                               key=f"strat:{strat.name}:{inst.symbol}")
                    continue
                for o in orders:
                    self.submit(o, now)

        # 4. external signals (TradingView etc.)
        while True:
            try:
                sig = self.signals.get_nowait()
            except queue.Empty:
                break
            for o in self._signal_to_orders(sig):
                self.submit(o, now)

        # 5. journal + heartbeat
        if self.ticks % self.equity_every == 0:
            self.journal.log_equity(now, self.broker.equity(), self.broker.cash(), len(self.broker.positions()))
        if self.heartbeat_path:
            self.heartbeat_path.write_text(json.dumps(self.status(), default=str))
        self.save_state()

    def status(self) -> dict:
        return {
            "broker": self.broker.name, "live": self.broker.is_live,
            "last_tick": self.last_tick, "ticks": self.ticks, "errors": self.errors,
            "equity": round(self.broker.equity(), 2), "cash": round(self.broker.cash(), 2),
            "halted": self.risk.halted,
            "positions": {p.instrument.symbol: p.qty for p in self.broker.positions()},
            "data_issues": dict(self._data_issues),
        }

    def safe_step(self, now: datetime) -> None:
        try:
            self.step(now)
        except Exception as e:     # never let one bad tick kill a 24/7 process
            self.errors += 1
            self.journal.log_event(now, f"tick failed: {e!r}\n{traceback.format_exc()}", "ERROR")
            self.notifier.send(f"[ERROR] tick failed: {e!r}", key="tick-failed")

    def _open_symbols(self, now: datetime) -> set[str]:
        return {s for s, i in self.instruments.items() if is_market_open(i.asset_class, now)}

    # ---------- run modes ----------
    def run_simulation(self, start: datetime, steps: int, minutes_per_step: int = 5) -> None:
        """Fast-forward through simulated time (no sleeping). Used for testing/previews."""
        now = start
        self.journal.log_event(now, f"simulation start: {steps} steps x {minutes_per_step}m")
        for _ in range(steps):
            self.safe_step(now)
            self.feed.advance(self._open_symbols(now))
            now += timedelta(minutes=minutes_per_step)
        self.journal.log_event(now, f"simulation end: equity {self.broker.equity():,.2f}")

    def run_forever(self, interval_seconds: float = 60) -> None:
        """Real-time loop for 24/7 operation. Stops cleanly on Ctrl+C / SIGTERM."""
        def _stop(*_):
            self._stop = True
        signal.signal(signal.SIGINT, _stop)
        signal.signal(signal.SIGTERM, _stop)

        start = datetime.now(timezone.utc)
        self.restore_state(start)
        self.journal.log_event(start, f"bot started (broker={self.broker.name})")
        self.notifier.send(f"Trading bot started (paper={not self.broker.is_live}), equity {self.broker.equity():,.2f}")
        while not self._stop:
            started = time.monotonic()
            now = datetime.now(timezone.utc)
            self.safe_step(now)
            self.feed.advance(self._open_symbols(now))
            # Sleep in small slices so shutdown is responsive.
            while not self._stop and time.monotonic() - started < interval_seconds:
                time.sleep(min(0.5, interval_seconds))
        self.save_state()
        self.journal.log_event(datetime.now(timezone.utc), "bot stopped")
        self.notifier.send("Trading bot stopped", wait=True)
