"""The order gateway: the only path from an idea to a broker.

idea (scanner / Claude / Matthew) -> RiskManager PASS/BLOCK -> optional human approval
-> broker (paper/sandbox/dry-run only) -> journal. Then it manages the position:
stop, half off at 2R with stop to entry, final target, time stops, flatten.
Swing setups (config.SWING_SETUPS, e.g. "D: Daily trend") keep only the stop, time stop
and kill switch: no partials, no targets, no end-of-day flatten, and they can scale in/out.
Every decision is written to the journal's audit log with its reason.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Callable

from .brokers.base import Broker, BrokerSafetyError, OrderRejected
from .config import LIVE_TRADING_ENABLED, SWING_SETUPS
from .indicators import ET
from .journal import Journal, parse_ts
from .models import AssetClass, Bar, Decision, OrderPlan, Signal
from .market_hours import shift_for_early_close
from .risk import AccountState, RiskManager, TrendRiskManager

def _dir(t) -> int:
    """+1 for a long trade row, -1 for a short (journals from before shorts have no side: long)."""
    try:
        return -1 if t["side"] == "SELL" else 1
    except (IndexError, KeyError):
        return 1


PROFIT_LOCK_AT = 0.75    # explore profile: once 75% of the way to the final target...
PROFIT_LOCK_KEEP = 0.5   # ...the stop locks in at least half of that move

Approver = Callable[[OrderPlan], bool]
Alert = Callable[[str], None]


class OrderGateway:
    def __init__(
        self,
        account: str,
        asset_class: AssetClass,
        broker: Broker,
        journal: Journal,
        base_equity: float,
        risk: RiskManager | TrendRiskManager | None = None,
        approver: Approver | None = None,
        who: str = "Claude (paper autopilot)",
        alert: Alert | None = None,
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
        self.alert = alert

    def _notify(self, text: str) -> None:
        if self.alert is not None:
            try:
                self.alert(f"[{self.account}] {text}")
            except Exception:
                pass  # an alert failing must never affect trading

    # --- state ---------------------------------------------------------------
    def killed_today(self, now: datetime) -> str | None:
        today = now.astimezone(ET).date()
        for e in self.journal.events(self.account, limit=500):
            if e["kind"] == "kill" and parse_ts(e["ts"]).astimezone(ET).date() == today:
                return json.loads(e["detail"] or "{}").get("reason") or "kill switch"
        return None

    def drawdown_reset_at(self) -> datetime | None:
        for e in self.journal.events(self.account, limit=2000):
            if e["kind"] == "drawdown_reset":
                return parse_ts(e["ts"])
        return None

    def state(self, now: datetime) -> AccountState:
        s = AccountState.from_journal(self.journal, self.account, self.asset_class, self.base_equity, now,
                                      peak_since=self.drawdown_reset_at())
        s.killed_reason = self.killed_today(now)
        return s

    def resume_after_drawdown(self, reason: str, now: datetime | None = None) -> None:
        """A human reviewed the journal after a drawdown halt: restart the peak from today's equity."""
        now = now or datetime.now(timezone.utc)
        self._log("drawdown_reset", None, now, reason=reason)
        self._notify(f"drawdown halt reset by a human: {reason}")

    def _log(self, kind: str, symbol: str | None, now: datetime, **detail):
        self.journal.log_event(self.account, kind, symbol, detail, ts=now)

    # --- entries ---------------------------------------------------------------
    def paused(self) -> str | None:
        """The dashboard's Pause (stored by the daemon in the journal) applies to every gateway,
        including the autopilots running in their own processes."""
        for e in self.journal.db.execute(
                "SELECT kind, detail FROM events WHERE account='daemon' AND kind IN ('pause','resume') "
                "ORDER BY id DESC LIMIT 1"):
            if e["kind"] == "pause":
                return json.loads(e["detail"] or "{}").get("reason") or "paused"
        return None

    def check(self, sig: Signal, now: datetime | None = None) -> Decision:
        now = now or datetime.now(timezone.utc)
        d = self.risk.evaluate(sig, self.state(now), now)
        why = self.paused()
        if why:
            return Decision(False, [f"paused from the dashboard ({why}); stops are still watched"]
                            + ([] if d.approved else d.reasons))
        return d

    def submit(self, sig: Signal, now: datetime | None = None, who: str | None = None) -> Decision:
        now = now or datetime.now(timezone.utc)
        d = self.check(sig, now)
        self._log("pass" if d.approved else "block", sig.symbol, now, setup=sig.setup, entry=sig.entry,
                  stop=sig.stop, reasons=d.reasons)
        if not d.approved:
            return d
        plan = d.plan
        sig = plan.signal   # the risk gate may have adjusted it (explore profile stop floor)
        if self.approver is not None and not self.approver(plan):
            self._log("declined", sig.symbol, now, setup=sig.setup)
            return Decision(False, ["not approved by Matthew (no reply = no trade)"], plan)
        try:
            fill = self.broker.place_entry(plan)
        except OrderRejected as e:   # the broker refused it: record it as blocked and carry on
            why = f"broker refused the order: {e}"[:300]
            self._log("block", sig.symbol, now, setup=sig.setup, entry=sig.entry, stop=sig.stop, reasons=[why])
            return Decision(False, [why], plan)
        exp = now + timedelta(hours=sig.time_stop_hours) if sig.time_stop_hours else None
        swing = sig.setup in SWING_SETUPS
        final = sig.target2 or sig.target1
        tid = self.journal.open_trade(
            opened_at=now, account=self.account, asset_class=sig.asset_class.value, symbol=sig.symbol,
            setup=sig.setup, who=who or self.who, mode=self.broker.mode, entry=fill.price, stop=sig.stop,
            target1=None if swing else (final if sig.single_target else sig.target1), side=sig.side,
            target2=None if swing else (sig.target2 or sig.target1), qty=plan.quantity,
            risk_dollars=plan.risk_dollars, fees=fill.fee, time_stop_at=exp, exit_by_et=sig.exit_by_et,
            order_ids=fill.order_id, note=sig.reason,
        )
        self._log("entry", sig.symbol, now, trade_id=tid, qty=plan.quantity, price=fill.price,
                  status=fill.status, order_id=fill.order_id)
        verb = "sold short" if sig.side == "SELL" else "bought"
        self._notify(f"#{tid} {sig.symbol}: {verb} {plan.quantity:g} @ {fill.price:.4f} ({sig.setup}), "
                     f"stop {sig.stop:.4f}")
        return Decision(True, d.reasons + [f"trade #{tid} opened"], plan)

    def scale_in(self, trade_id: int, qty: float, price: float, now: datetime | None = None,
                 reason: str = "scale in") -> str:
        """Add to an open swing position. The journal keeps a quantity-weighted average entry."""
        now = now or datetime.now(timezone.utc)
        t = self.journal.get(trade_id)
        if t["status"] != "open" or t["setup"] not in SWING_SETUPS:
            raise BrokerSafetyError("only open swing trades can be scaled into")
        if self.killed_today(now):
            raise BrokerSafetyError("kill switch is on: no adding to positions")
        if qty <= 0:
            raise ValueError("scale-in qty must be positive")
        sig = Signal(t["symbol"], AssetClass(t["asset_class"]), t["setup"], price, t["stop"], reason=reason)
        plan = OrderPlan(signal=sig, quantity=qty, risk_dollars=round((price - t["stop"]) * qty, 2),
                         notional=round(qty * price, 2))
        fill = self.broker.place_entry(plan)
        rem = t["remaining_qty"]
        avg = (t["entry"] * rem + fill.price * qty) / (rem + qty)
        self.journal.update_trade(
            trade_id, entry=avg, qty=t["qty"] + qty, remaining_qty=round(rem + qty, 8),
            risk_dollars=round(t["risk_dollars"] + max(0.0, fill.price - t["stop"]) * qty, 2),
            fees=t["fees"] + fill.fee,
        )
        self._log("scale_in", t["symbol"], now, trade_id=trade_id, qty=qty, price=fill.price, reason=reason)
        msg = f"#{trade_id} {t['symbol']}: added {qty:g} @ {fill.price:.4f} ({reason})"
        self._notify(msg)
        return msg

    def reduce(self, trade_id: int, qty: float, price: float, reason: str, now: datetime | None = None) -> str:
        """Sell part (or all) of an open position at `price`. Selling is always allowed."""
        return self._exit(trade_id, qty, price, reason, now or datetime.now(timezone.utc))

    # --- position management ------------------------------------------------
    def move_stop(self, trade_id: int, new_stop: float, now: datetime | None = None) -> None:
        t = self.journal.get(trade_id)
        if _dir(t) * (new_stop - t["stop"]) < 0:
            raise BrokerSafetyError("Never widen a stop (rulebook hard limit).")
        if _dir(t) < 0:
            self.broker.update_stop(t["symbol"], t["remaining_qty"], new_stop, side="BUY")
        else:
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
            d = _dir(t)
            worst = bar.low if d > 0 else bar.high     # the bar's worst price for this trade
            best = bar.high if d > 0 else bar.low
            past = lambda price, level: d * (price - level) >= 0   # noqa: E731  price at/through level
            if past(t["stop"], worst):
                # gap through the stop fills worse
                px = min(t["stop"], bar.open) if d > 0 else max(t["stop"], bar.open)
                actions.append(self._exit(tid, t["remaining_qty"], px, "stop", now))
                continue
            if t["target1"] is None:  # swing setup: no partial or final target
                pass
            elif t["target2"] and past(t["target1"], t["target2"]) and past(best, t["target2"]):
                # final target at or inside 2R (explore profile, or a single-target trade): take it all there
                actions.append(self._exit(tid, t["remaining_qty"], t["target2"], "final target", now))
                continue
            elif not t["took_partial"] and past(best, t["target1"]):
                half = t["remaining_qty"] / 2
                half = float(int(half)) if t["asset_class"] == "stock" else round(half, 6)
                if half > 0:
                    actions.append(self._exit(tid, half, t["target1"], "half at 2R", now))
                self.journal.update_trade(tid, took_partial=1)
                if self.journal.get(tid)["status"] == "open":
                    be = max(t["stop"], t["entry"]) if d > 0 else min(t["stop"], t["entry"])
                    self.move_stop(tid, be, now)
                t = self.journal.get(tid)
            if t["status"] == "open" and t["took_partial"] and t["target2"] and past(best, t["target2"]):
                actions.append(self._exit(tid, t["remaining_qty"], t["target2"], "final target", now))
                continue
            if t["status"] == "open":
                reason = self._time_exit(t, bar, now) or (
                    "kill switch flatten" if self.killed_today(now) else None
                )
                if reason:
                    actions.append(self._exit(tid, t["remaining_qty"], bar.close, reason, now))
                    continue
                trail = self._trailing_stop(t, bar)
                if trail is not None:
                    self.move_stop(tid, trail, now)
                    actions.append(f"#{tid} {symbol}: trailing stop raised to {trail:g}")
        return actions

    def _trailing_stop(self, t, bar: Bar) -> float | None:
        """Freqtrade-style trailing stop for day trades: once the high is trailing_start_r R above
        entry, keep the stop trailing_distance_r R below the high. Only ever raises the stop.
        1R comes from the journal's 2R target (target1 = entry + 2R).

        Profit lock: once the high has covered PROFIT_LOCK_AT of the way to the final target,
        the stop goes to at least PROFIT_LOCK_KEEP of that distance above entry, so a trade
        that nearly reaches its target and turns still banks most of the move."""
        cfg = self.risk.cfg
        start = getattr(cfg, "trailing_start_r", None)
        if start is None or t["target1"] is None or _dir(t) < 0:
            return None
        r0 = (t["target1"] - t["entry"]) / 2
        if r0 <= 0:
            return None
        nd = 2 if t["asset_class"] == "stock" else 8
        cands = []
        if bar.high >= t["entry"] + start * r0:
            cands.append(bar.high - cfg.trailing_distance_r * r0)
        final = t["target2"] or t["target1"]
        span = final - t["entry"]
        if span > 0 and bar.high >= t["entry"] + PROFIT_LOCK_AT * span:
            cands.append(t["entry"] + PROFIT_LOCK_KEEP * span)
        if not cands:
            return None
        new_stop = round(max(cands), nd)
        return new_stop if new_stop > t["stop"] else None

    def _time_exit(self, t, bar: Bar, now: datetime) -> str | None:
        close_time = bar.ts + timedelta(minutes=5)
        if t["time_stop_at"] and now >= parse_ts(t["time_stop_at"]):
            return "time stop"
        if t["setup"] in SWING_SETUPS:
            return None
        if t["asset_class"] == "stock":
            et = close_time.astimezone(ET)
            hm = et.strftime("%H:%M")
            exit_by = shift_for_early_close(t["exit_by_et"], et.date()) if t["exit_by_et"] else None
            if exit_by and hm >= exit_by:
                return f"setup window ended {exit_by} ET"
            flatten = shift_for_early_close(self.risk.cfg.stock_flatten_et, et.date())
            if hm >= flatten:
                return "end of day flatten" + (" (early close)" if flatten != self.risk.cfg.stock_flatten_et else "")
        return None

    def _exit(self, tid: int, qty: float, price: float, reason: str, now: datetime) -> str:
        t = self.journal.get(tid)
        qty = min(qty, t["remaining_qty"])
        d = _dir(t)
        if d < 0:   # covering a short = buying back
            fill = self.broker.place_exit(t["symbol"], qty, price, reason, side="BUY")
        else:
            fill = self.broker.place_exit(t["symbol"], qty, price, reason)
        realized = t["realized"] + d * (fill.price - t["entry"]) * qty
        fees = t["fees"] + fill.fee
        remaining = round(t["remaining_qty"] - qty, 8)
        upd = dict(realized=realized, fees=fees, remaining_qty=remaining)
        if remaining <= 0:
            pnl = realized - fees
            avg_exit = t["entry"] + d * realized / t["qty"]
            upd.update(status="closed", closed_at=now, pnl=round(pnl, 2), exit_price=round(avg_exit, 6),
                       r_multiple=round(pnl / t["risk_dollars"], 2) if t["risk_dollars"] else 0.0,
                       followed_rules=1, mistake_tag="none")
        self.journal.update_trade(tid, **upd)
        self._log("exit", t["symbol"], now, trade_id=tid, qty=qty, price=fill.price, reason=reason)
        msg = f"#{tid} {t['symbol']}: {'bought back' if d < 0 else 'sold'} {qty:g} @ {fill.price:.4f} ({reason})"
        if remaining <= 0:
            msg += f", closed P&L {upd['pnl']:+.2f}"
        self._notify(msg)
        if remaining <= 0:
            self._after_close(now)
        return msg

    def _after_close(self, now: datetime) -> None:
        """Claude stop: if a day limit is now hit, kill switch on and flatten."""
        s = AccountState.from_journal(self.journal, self.account, self.asset_class, self.base_equity, now)
        if self.risk.day_limit_hit(s):
            self.kill("daily limit hit", now)

    def kill(self, reason: str, now: datetime | None = None, prices: dict[str, float] | None = None) -> list[str]:
        """Kill switch: no new entries today; flatten open positions if prices are given."""
        now = now or datetime.now(timezone.utc)
        if not self.killed_today(now):
            self._log("kill", None, now, reason=reason)
            self._notify(f"KILL SWITCH: {reason}")
        out = []
        for t in self.journal.open_trades(self.account):
            if prices and t["symbol"] in prices:
                out.append(self._exit(t["id"], t["remaining_qty"], prices[t["symbol"]], f"kill: {reason}", now))
        return out
