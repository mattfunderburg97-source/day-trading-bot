"""The order gateway: the only path from an idea to a broker.

idea (scanner / Claude / Matthew) -> RiskManager PASS/BLOCK -> optional human approval
-> broker (paper/sandbox/dry-run only) -> journal. Then it manages the position:
stop, half off at 2R with stop to entry, final target, time stops, flatten.
Every decision is written to the journal's audit log with its reason.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Callable

from .brokers.base import Broker, BrokerSafetyError
from .config import LIVE_TRADING_ENABLED
from .indicators import ET
from .journal import Journal, parse_ts
from .models import AssetClass, Bar, Decision, OrderPlan, Signal
from .risk import AccountState, RiskManager

Approver = Callable[[OrderPlan], bool]


class OrderGateway:
    def __init__(
        self,
        account: str,
        asset_class: AssetClass,
        broker: Broker,
        journal: Journal,
        base_equity: float,
        risk: RiskManager | None = None,
        approver: Approver | None = None,
        who: str = "Claude (paper autopilot)",
    ):
        if not broker.is_paper and not LIVE_TRADING_ENABLED:
            raise BrokerSafetyError(f"{broker.name} is not a paper/sandbox broker; live trading is off in v0.1")
        self.account = account
        self.asset_class = asset_class
        self.broker = broker
        self.journal = journal
        self.base_equity = base_equity
        self.risk = risk or RiskManager()
        self.approver = approver
        self.who = who

    # --- state ---------------------------------------------------------------
    def killed_today(self, now: datetime) -> str | None:
        today = now.astimezone(ET).date()
        for e in self.journal.events(self.account, limit=500):
            if e["kind"] == "kill" and parse_ts(e["ts"]).astimezone(ET).date() == today:
                return json.loads(e["detail"] or "{}").get("reason") or "kill switch"
        return None

    def state(self, now: datetime) -> AccountState:
        s = AccountState.from_journal(self.journal, self.account, self.asset_class, self.base_equity, now)
        s.killed_reason = self.killed_today(now)
        return s

    def _log(self, kind: str, symbol: str | None, now: datetime, **detail):
        self.journal.log_event(self.account, kind, symbol, detail, ts=now)

    # --- entries ---------------------------------------------------------------
    def check(self, sig: Signal, now: datetime | None = None) -> Decision:
        now = now or datetime.now(timezone.utc)
        return self.risk.evaluate(sig, self.state(now), now)

    def submit(self, sig: Signal, now: datetime | None = None, who: str | None = None) -> Decision:
        now = now or datetime.now(timezone.utc)
        d = self.check(sig, now)
        self._log("pass" if d.approved else "block", sig.symbol, now, setup=sig.setup, entry=sig.entry,
                  stop=sig.stop, reasons=d.reasons)
        if not d.approved:
            return d
        plan = d.plan
        if self.approver is not None and not self.approver(plan):
            self._log("declined", sig.symbol, now, setup=sig.setup)
            return Decision(False, ["not approved by Matthew (no reply = no trade)"], plan)
        fill = self.broker.place_entry(plan)
        exp = now + timedelta(hours=sig.time_stop_hours) if sig.time_stop_hours else None
        tid = self.journal.open_trade(
            opened_at=now, account=self.account, asset_class=sig.asset_class.value, symbol=sig.symbol,
            setup=sig.setup, who=who or self.who, mode=self.broker.mode, entry=fill.price, stop=sig.stop,
            target1=sig.target1, target2=sig.target2 or sig.target1, qty=plan.quantity,
            risk_dollars=plan.risk_dollars, fees=fill.fee, time_stop_at=exp, exit_by_et=sig.exit_by_et,
            order_ids=fill.order_id, note=sig.reason,
        )
        self._log("entry", sig.symbol, now, trade_id=tid, qty=plan.quantity, price=fill.price,
                  status=fill.status, order_id=fill.order_id)
        return Decision(True, d.reasons + [f"trade #{tid} opened"], plan)

    # --- position management ------------------------------------------------
    def move_stop(self, trade_id: int, new_stop: float, now: datetime | None = None) -> None:
        t = self.journal.get(trade_id)
        if new_stop < t["stop"]:
            raise BrokerSafetyError("Never widen a stop (rulebook hard limit).")
        self.broker.update_stop(t["symbol"], t["remaining_qty"], new_stop)
        self.journal.update_trade(trade_id, stop=new_stop)
        self._log("stop_moved", t["symbol"], now or datetime.now(timezone.utc), trade_id=trade_id, stop=new_stop)

    def on_bar(self, symbol: str, bar: Bar, now: datetime | None = None) -> list[str]:
        """Feed each new closed bar. Conservative: if a bar hits stop and target, the stop wins."""
        now = now or bar.ts
        actions: list[str] = []
        for t in self.journal.open_trades(self.account):
            if t["symbol"] != symbol:
                continue
            tid = t["id"]
            if bar.low <= t["stop"]:
                px = min(t["stop"], bar.open)  # gap through the stop fills worse
                actions.append(self._exit(tid, t["remaining_qty"], px, "stop", now))
                continue
            if not t["took_partial"] and bar.high >= t["target1"]:
                half = t["remaining_qty"] / 2
                half = float(int(half)) if t["asset_class"] == "stock" else round(half, 6)
                if half > 0:
                    actions.append(self._exit(tid, half, t["target1"], "half at 2R", now))
                self.journal.update_trade(tid, took_partial=1)
                if self.journal.get(tid)["status"] == "open":
                    self.move_stop(tid, max(t["stop"], t["entry"]), now)
                t = self.journal.get(tid)
            if t["status"] == "open" and t["took_partial"] and bar.high >= t["target2"]:
                actions.append(self._exit(tid, t["remaining_qty"], t["target2"], "final target", now))
                continue
            if t["status"] == "open":
                reason = self._time_exit(t, bar, now) or (
                    "kill switch flatten" if self.killed_today(now) else None
                )
                if reason:
                    actions.append(self._exit(tid, t["remaining_qty"], bar.close, reason, now))
        return actions

    def _time_exit(self, t, bar: Bar, now: datetime) -> str | None:
        close_time = bar.ts + timedelta(minutes=5)
        if t["time_stop_at"] and now >= parse_ts(t["time_stop_at"]):
            return "time stop"
        if t["asset_class"] == "stock":
            hm = close_time.astimezone(ET).strftime("%H:%M")
            if t["exit_by_et"] and hm >= t["exit_by_et"]:
                return f"setup window ended {t['exit_by_et']} ET"
            if hm >= self.risk.cfg.stock_flatten_et:
                return "end of day flatten"
        return None

    def _exit(self, tid: int, qty: float, price: float, reason: str, now: datetime) -> str:
        t = self.journal.get(tid)
        qty = min(qty, t["remaining_qty"])
        fill = self.broker.place_exit(t["symbol"], qty, price, reason)
        realized = t["realized"] + (fill.price - t["entry"]) * qty
        fees = t["fees"] + fill.fee
        remaining = round(t["remaining_qty"] - qty, 8)
        upd = dict(realized=realized, fees=fees, remaining_qty=remaining)
        if remaining <= 0:
            pnl = realized - fees
            avg_exit = t["entry"] + realized / t["qty"]
            upd.update(status="closed", closed_at=now, pnl=round(pnl, 2), exit_price=round(avg_exit, 6),
                       r_multiple=round(pnl / t["risk_dollars"], 2) if t["risk_dollars"] else 0.0,
                       followed_rules=1, mistake_tag="none")
        self.journal.update_trade(tid, **upd)
        self._log("exit", t["symbol"], now, trade_id=tid, qty=qty, price=fill.price, reason=reason)
        msg = f"#{tid} {t['symbol']}: sold {qty:g} @ {fill.price:.4f} ({reason})"
        if remaining <= 0:
            self._after_close(now)
        return msg

    def _after_close(self, now: datetime) -> None:
        """Claude stop: if a day limit is now hit, kill switch on and flatten."""
        s = AccountState.from_journal(self.journal, self.account, self.asset_class, self.base_equity, now)
        c = self.risk.cfg
        if s.day_pnl <= -c.daily_loss_limit * s.day_start_equity or s.losses_today >= c.max_losses_per_day:
            self.kill("daily limit hit", now)

    def kill(self, reason: str, now: datetime | None = None, prices: dict[str, float] | None = None) -> list[str]:
        """Kill switch: no new entries today; flatten open positions if prices are given."""
        now = now or datetime.now(timezone.utc)
        if not self.killed_today(now):
            self._log("kill", None, now, reason=reason)
        out = []
        for t in self.journal.open_trades(self.account):
            if prices and t["symbol"] in prices:
                out.append(self._exit(t["id"], t["remaining_qty"], prices[t["symbol"]], f"kill: {reason}", now))
        return out
