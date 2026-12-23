"""Manual mode: the bot scouts SPY and QQQ, Matthew decides.

Runs inside `tradebot daemon` when MANUAL_MODE is set (e.g. MANUAL_MODE=SPY,QQQ):
1. after each closed 5-minute bar (9:35-15:30 ET) it runs the A/B/C rules on both symbols, longs
   and shorts, and every setup that passes every rule becomes an ALERT: Discord message + a card on
   the dashboard's Manual tab, with entry, stop, 2R target, size and the full checklist;
2. an alert can be TAKEN from the dashboard for 15 minutes: it enters at the current price with the
   alert's stop (target re-measured at 2R from the new price), through the "manual" risk profile:
   $100 risk, done for the day at -$200, 3 trades a day, 30-minute break after 2 losses in a row;
3. open trades are managed like the day trader's (stop, target, 15:55 flatten) and can be CLOSED
   from the dashboard at any time;
4. a SCORECARD (dashboard + Discord every Friday after the close) answers the real question:
   after enough trades, do your picks beat a coin flip?

Paper only, in the local simulator (account "manual"), so it never touches the Alpaca positions of
the RSI(2) swing. The A/B/C rules are NOT a proven edge (2019-2026 test: about breakeven to slightly
negative): they are a shortlist to look at, and the journal measures your judgement on top of them.
"""
from __future__ import annotations

import json
import math
import statistics as st
from dataclasses import asdict
from datetime import datetime, timedelta, timezone

from .indicators import ET, et_date
from .journal import MISTAKE_TAGS, parse_ts
from .market_hours import is_trading_day
from .models import AssetClass, Bar, Signal
from .setups.spy_day import DayIdea, DayParams, build_context, scan

ACCOUNT = "manual"
REAL_ACCOUNT = "real"          # trades Matthew placed with real money (diary only)
ALERT_TTL = timedelta(minutes=15)
REPEAT_GAP = timedelta(minutes=30)       # same symbol + setup + side not re-alerted sooner
MAX_ALERTS_PER_SYMBOL_DAY = 8
TARGET_R = 2.0
MIN_TRADES_TO_JUDGE = 30


def _dir(side: str) -> int:
    return -1 if side == "SELL" else 1


class ManualDesk:
    def __init__(self, gw, symbols=("SPY", "QQQ"), bars_fn=None, closes=None, notify=None,
                 params: DayParams | None = None, letters: str = "ABC"):
        from .spyday import DailyCloses, five_min_bars
        self.gw = gw
        self.symbols = [s.upper() for s in symbols]
        self.bars_fn = bars_fn or five_min_bars
        self.closes = closes or {s: DailyCloses(symbol=s) for s in self.symbols}
        self.notify = notify or (lambda text: None)
        self.params = params or DayParams(sides="BS")
        self.letters = letters
        self._seen: dict[str, datetime] = {}     # symbol -> last bar handled
        self._last: dict[str, Bar] = {}          # symbol -> last closed bar
        self._next_fetch: dict[str, datetime] = {}

    # --- the loop (called every daemon step) ---------------------------------
    def step(self, now: datetime | None = None) -> list[str]:
        now = now or datetime.now(timezone.utc)
        et = now.astimezone(ET)
        hm = et.strftime("%H:%M")
        out: list[str] = []
        if et.weekday() < 5 and is_trading_day(et.date()) and "09:35" <= hm <= "16:05":
            for sym in self.symbols:
                if now < self._next_fetch.get(sym, now - timedelta(seconds=1)):
                    continue
                try:
                    out += self._symbol_step(sym, now)
                except Exception as e:   # one bad fetch never stops the daemon
                    out.append(f"manual {sym}: {type(e).__name__}: {str(e)[:150]}")
                    self._next_fetch[sym] = now + timedelta(seconds=60)
        out += self._weekly_scorecard(now)
        return out

    def _symbol_step(self, sym: str, now: datetime) -> list[str]:
        bars = self.bars_fn(sym, 5)
        if not bars:
            self._next_fetch[sym] = now + timedelta(seconds=60)
            return []
        last = bars[-1]
        close_at = last.ts + timedelta(minutes=5)
        # the next bar closes 5 minutes after this one: no need to ask before then (+ a little slack)
        self._next_fetch[sym] = close_at + timedelta(minutes=5, seconds=15)
        if self._seen.get(sym) == last.ts:
            return []
        self._seen[sym] = last.ts
        self._last[sym] = last
        out: list[str] = []
        if any(t["symbol"] == sym for t in self.gw.journal.open_trades(ACCOUNT)):
            self.gw.journal.set_mark(ACCOUNT, sym, last.close, close_at)
        out += self.gw.on_bar(sym, last, close_at)
        if now - close_at > timedelta(minutes=8):
            return out                      # stale data: manage trades, but alert on nothing
        ctx = build_context(bars, self.closes[sym].before(et_date(last.ts)))
        if ctx is None:
            return out
        for idea in scan(ctx, self.params, self.letters):
            if idea.passed:
                msg = self._alert(sym, idea, now)
                if msg:
                    out.append(msg)
        return out

    # --- alerts ----------------------------------------------------------------
    def _today_alerts(self, now: datetime) -> list[dict]:
        today = now.astimezone(ET).date()
        rows = []
        for e in self.gw.journal.events(ACCOUNT, limit=400):
            if e["kind"] != "alert" or parse_ts(e["ts"]).astimezone(ET).date() != today:
                continue
            d = json.loads(e["detail"] or "{}")
            d["ts"] = e["ts"]
            rows.append(d)
        return rows   # newest first

    def _alert(self, sym: str, idea: DayIdea, now: datetime) -> str | None:
        if self.gw.paused():
            return None
        today = self._today_alerts(now)
        if sum(1 for a in today if a["symbol"] == sym) >= MAX_ALERTS_PER_SYMBOL_DAY:
            return None
        for a in today:
            if (a["symbol"], a["setup"], a["side"]) == (sym, idea.setup, idea.side) \
                    and now - parse_ts(a["ts"]) < REPEAT_GAP:
                return None
        et = now.astimezone(ET)
        aid = f"{sym}-{et:%H%M}-{idea.setup[0]}{'S' if idea.side == 'SELL' else 'L'}"
        target = idea.target(TARGET_R)
        risk_ps = abs(idea.entry - idea.stop)
        cfg = self.gw.risk.cfg
        qty = math.floor(min(cfg.risk_dollars / risk_ps, (cfg.max_position_dollars or 1e12) / idea.entry)) if risk_ps else 0
        detail = {"id": aid, "symbol": sym, "setup": idea.setup, "side": idea.side, "entry": idea.entry,
                  "stop": idea.stop, "target": target, "qty": qty, "candle": idea.candle,
                  "expires": (now + ALERT_TTL).isoformat(), "checks": [asdict(c) for c in idea.checks]}
        self.gw.journal.log_event(ACCOUNT, "alert", sym, detail, ts=now)
        side = "SHORT" if idea.side == "SELL" else "LONG"
        why = "; ".join(c.rule for c in idea.checks if c.ok)[:300]
        text = (f"🔔 {sym} {side} setup ({aid}): {idea.setup}\n"
                f"entry ~{idea.entry:.2f}, stop {idea.stop:.2f} (${risk_ps:.2f}/share), target {target:.2f} (2R)\n"
                f"paper size at ${cfg.risk_dollars:g} risk: {qty} shares. Candle: {idea.candle}\n"
                f"why: {why}\n"
                f"Take or skip it on the dashboard's Manual tab within 15 minutes (until {(et + ALERT_TTL):%H:%M} ET). "
                f"Not a proven edge: your journal will tell.")
        self.notify(text)
        return f"manual alert {aid}: {idea.setup} {side} {idea.entry} stop {idea.stop}"

    # --- your decisions ---------------------------------------------------------
    def take(self, alert_id: str, now: datetime | None = None) -> str:
        now = now or datetime.now(timezone.utc)
        a = next((x for x in self._today_alerts(now) if x.get("id") == alert_id), None)
        if a is None:
            return f"take {alert_id}: no such alert today"
        if any(e["kind"] == "taken" and json.loads(e["detail"] or "{}").get("id") == alert_id
               for e in self.gw.journal.events(ACCOUNT, limit=400)):
            return f"take {alert_id}: already taken"
        if now > parse_ts(a["expires"]):
            return f"take {alert_id}: expired at {parse_ts(a['expires']).astimezone(ET):%H:%M} ET (setups go stale)"
        last = self._last.get(a["symbol"])
        if last is None or now - (last.ts + timedelta(minutes=5)) > timedelta(minutes=10):
            return f"take {alert_id}: no fresh {a['symbol']} price, try again in a minute"
        d, price, stop = _dir(a["side"]), last.close, a["stop"]
        if d * (price - stop) <= 0:
            return f"take {alert_id}: price {price:.2f} is already past the stop {stop:.2f}"
        target = round(price + d * TARGET_R * abs(price - stop), 2)
        sig = Signal(symbol=a["symbol"], asset_class=AssetClass.STOCK, setup=f"M: {a['setup']}", entry=price,
                     stop=stop, target2=target, ts=last.ts, side=a["side"], single_target=True,
                     reason=f"manual pick of alert {alert_id}: " + "; ".join(c["rule"] for c in a["checks"])[:700])
        dec = self.gw.submit(sig, now, who="Matthew (manual mode)")
        if dec.approved:
            self.gw._log("taken", a["symbol"], now, id=alert_id)
        return f"take {alert_id}: {dec}"

    def close(self, trade_id: int, now: datetime | None = None) -> str:
        now = now or datetime.now(timezone.utc)
        t = self.gw.journal.get(int(trade_id))
        if t is None or t["account"] != ACCOUNT or t["status"] != "open":
            return f"close #{trade_id}: not an open manual trade"
        last = self._last.get(t["symbol"])
        mark = self.gw.journal.marks().get((ACCOUNT, t["symbol"]))
        if last is not None:
            price = last.close
        elif mark:
            price = mark[0]
        else:
            return f"close #{trade_id}: no current {t['symbol']} price yet, try again in a minute"
        return self.gw.reduce(t["id"], t["remaining_qty"], price, "closed by Matthew", now)

    # --- how am I doing? --------------------------------------------------------
    def log_real(self, f: dict, now: datetime | None = None) -> str:
        """Journal a REAL-money trade Matthew placed himself in Webull (account "real").
        Nothing is sent to any broker: this is a diary entry, kept apart from every paper account."""
        now = now or datetime.now(timezone.utc)
        try:
            opened = parse_ts(f["opened"]) if f.get("opened") else now
            tid = self.gw.journal.add_manual_trade(
                account=REAL_ACCOUNT, asset_class="stock", symbol=f["symbol"], setup=f["setup"],
                entry=float(f["entry"]), stop=float(f["stop"]), exit_price=float(f["exit"]), qty=float(f["qty"]),
                opened_at=opened, closed_at=now, fees=float(f.get("fees") or 0), who="Matthew (real money)",
                followed_rules=bool(f.get("followed", True)), mistake_tag=f.get("mistake") or "none",
                note=f.get("note") or "", side=f["side"], mode="real",
            )
        except (KeyError, TypeError, ValueError) as e:
            return f"real trade not logged: {e}"
        t = self.gw.journal.get(tid)
        return (f"real trade #{tid} logged: {t['symbol']} {'short' if t['side'] == 'SELL' else 'long'} "
                f"{t['qty']:g} @ {t['entry']:g} -> {t['exit_price']:g}, P&L ${t['pnl']:+,.2f} ({t['r_multiple']:+.2f}R)")

    def scorecard(self, now: datetime | None = None, days: int | None = None, account: str = ACCOUNT) -> dict:
        now = now or datetime.now(timezone.utc)
        rows = [t for t in self.gw.journal.closed_trades(account)
                if days is None or now - parse_ts(t["closed_at"]) <= timedelta(days=days)]
        r = [t["pnl"] / t["risk_dollars"] for t in rows if t["risk_dollars"]]
        pnl = [t["pnl"] for t in rows]
        wins, losses = [x for x in pnl if x > 0], [x for x in pnl if x <= 0]
        by_setup: dict[str, list[float]] = {}
        for t in rows:
            by_setup.setdefault(t["setup"], []).append(t["pnl"])
        n = len(rows)
        t_stat = (st.mean(r) / st.stdev(r) * math.sqrt(len(r))) if len(r) > 2 and st.stdev(r) > 0 else 0.0
        if n < MIN_TRADES_TO_JUDGE:
            verdict = f"{n} trades so far: too few to judge, keep going until at least {MIN_TRADES_TO_JUDGE}."
        elif t_stat >= 2:
            verdict = "Your picks are beating a coin flip so far (t >= 2). Keep journaling to confirm."
        elif t_stat <= -2:
            verdict = "Your picks are losing more than luck explains (t <= -2). Rethink before risking money."
        else:
            verdict = "So far this looks like a coin flip: no clear edge yet."
        return {"trades": n, "wins": len(wins), "win_rate": len(wins) / n if n else 0.0,
                "avg_win": st.mean(wins) if wins else 0.0, "avg_loss": st.mean(losses) if losses else 0.0,
                "total": round(sum(pnl), 2), "avg_r": st.mean(r) if r else 0.0, "t_stat": round(t_stat, 2),
                "by_setup": {k: {"trades": len(v), "total": round(sum(v), 2)} for k, v in sorted(by_setup.items())},
                "verdict": verdict}

    def _weekly_scorecard(self, now: datetime) -> list[str]:
        et = now.astimezone(ET)
        if et.weekday() != 4 or et.strftime("%H:%M") < "16:05":
            return []
        week = f"{et.isocalendar()[0]}-W{et.isocalendar()[1]}"
        if any(e["kind"] == "scorecard" and json.loads(e["detail"] or "{}").get("week") == week
               for e in self.gw.journal.events(ACCOUNT, limit=200)):
            return []
        wk, all_ = self.scorecard(now, days=7), self.scorecard(now)
        self.gw._log("scorecard", None, now, week=week, week_card=wk, all_card=all_)
        self.notify(f"📒 Manual-mode scorecard, week {week}: {wk['trades']} trades, {wk['wins']} wins, "
                    f"P&L ${wk['total']:+,.2f}.\nAll time: {all_['trades']} trades, win rate {all_['win_rate']:.0%}, "
                    f"avg win ${all_['avg_win']:,.2f} vs avg loss ${all_['avg_loss']:,.2f}, total ${all_['total']:+,.2f}.\n"
                    f"{all_['verdict']}")
        return [f"manual scorecard sent for {week}"]

    # --- dashboard -------------------------------------------------------------
    def state(self, now: datetime | None = None) -> dict:
        now = now or datetime.now(timezone.utc)
        taken = {json.loads(e["detail"] or "{}").get("id") for e in self.gw.journal.events(ACCOUNT, limit=400)
                 if e["kind"] == "taken"}
        alerts = []
        for a in self._today_alerts(now):
            a = dict(a)
            a["status"] = "taken" if a["id"] in taken else ("expired" if now > parse_ts(a["expires"]) else "open")
            alerts.append(a)
        open_trades = [{k: t[k] for k in ("id", "symbol", "setup", "side", "entry", "stop", "target2", "remaining_qty",
                                          "opened_at")} for t in self.gw.journal.open_trades(ACCOUNT)]
        for t in open_trades:
            last = self._last.get(t["symbol"])
            if last is not None:
                t["price"] = last.close
                t["unrealized"] = round(_dir(t["side"]) * (last.close - t["entry"]) * t["remaining_qty"], 2)
        today = now.astimezone(ET).date()
        closed_today = [{k: t[k] for k in ("id", "symbol", "setup", "side", "entry", "exit_price", "pnl", "closed_at")}
                        for t in self.gw.journal.closed_trades(ACCOUNT)
                        if parse_ts(t["closed_at"]).astimezone(ET).date() == today]
        s = self.gw.state(now)
        c = self.gw.risk.cfg
        blocks = self.gw.risk.account_blocks(s, now)
        return {"symbols": self.symbols, "alerts": alerts, "open": open_trades, "closed_today": closed_today,
                "day_pnl": round(s.day_pnl, 2), "trades_today": s.trades_today,
                "limits": {"risk": c.risk_dollars, "loss": c.daily_loss_dollars, "goal": c.daily_goal_dollars,
                           "max_trades": c.max_trades_per_day, "tilt": f"{c.tilt_losses_in_row} losses in a row -> "
                                                                      f"{c.tilt_cooldown_minutes} min break"},
                "blocked": blocks, "scorecard": self.scorecard(now), "week": self.scorecard(now, days=7),
                "real": {"scorecard": self.scorecard(now, account=REAL_ACCOUNT),
                         "week": self.scorecard(now, days=7, account=REAL_ACCOUNT),
                         "recent": [{k: t[k] for k in ("id", "symbol", "setup", "side", "entry", "stop", "exit_price",
                                                       "qty", "pnl", "r_multiple", "closed_at", "followed_rules",
                                                       "mistake_tag", "note")}
                                    for t in self.gw.journal.closed_trades(REAL_ACCOUNT)[-15:][::-1]],
                         "mistakes": sorted(MISTAKE_TAGS)}}
