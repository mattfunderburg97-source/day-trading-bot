"""Hard risk limits from the rulebook, enforced in code.

The RiskManager is the only thing that can turn a Signal into a sized OrderPlan.
It does not care who suggested the trade (scanner, Claude, or Matthew): a rule
break is a BLOCK.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone

from .config import RiskConfig, TrendRiskConfig
from .indicators import ET
from .journal import Journal, parse_ts
from .market_hours import is_stock_market_open, is_trading_day, shift_for_early_close
from .models import AssetClass, Decision, OrderPlan, Signal


@dataclass
class AccountState:
    account: str
    asset_class: AssetClass
    equity: float
    day_start_equity: float
    week_start_equity: float
    peak_equity: float
    trades_today: int = 0
    losses_today: int = 0
    consecutive_losses: int = 0
    last_loss_at: datetime | None = None
    open_symbols: tuple = ()
    killed_reason: str | None = None

    @property
    def day_pnl(self) -> float:
        return self.equity - self.day_start_equity

    @property
    def week_pnl(self) -> float:
        return self.equity - self.week_start_equity

    @classmethod
    def from_journal(
        cls, journal: Journal, account: str, asset_class: AssetClass, base_equity: float, now: datetime,
        peak_since: datetime | None = None,
    ) -> "AccountState":
        """Rebuild today's state from the journal, so limits survive a restart.

        peak_since: a human reviewed a drawdown halt at this time ("tradebot resume"); the
        drawdown peak restarts from the equity at that moment.
        """
        today = now.astimezone(ET).date()
        week_start = today - timedelta(days=today.weekday())
        equity = peak = base_equity
        day_start = week_start_eq = None
        trades_today = losses_today = streak = 0
        last_loss = None
        for t in journal.closed_trades(account):
            closed = parse_ts(t["closed_at"]).astimezone(ET).date()
            if week_start_eq is None and closed >= week_start:
                week_start_eq = equity
            if day_start is None and closed >= today:
                day_start = equity
            if peak_since is not None and parse_ts(t["closed_at"]) <= peak_since:
                equity += t["pnl"] or 0.0
                peak = equity
                continue
            equity += t["pnl"] or 0.0
            peak = max(peak, equity)
            if (t["pnl"] or 0.0) <= 0:
                streak += 1
                last_loss = parse_ts(t["closed_at"])
                if closed == today:
                    losses_today += 1
            else:
                streak = 0
        for t in journal.closed_trades(account) + journal.open_trades(account):
            if parse_ts(t["opened_at"]).astimezone(ET).date() == today:
                trades_today += 1
        opens = tuple(t["symbol"] for t in journal.open_trades(account))
        return cls(
            account=account, asset_class=asset_class, equity=equity,
            day_start_equity=day_start if day_start is not None else equity,
            week_start_equity=week_start_eq if week_start_eq is not None else equity,
            peak_equity=peak, trades_today=trades_today, losses_today=losses_today,
            consecutive_losses=streak, last_loss_at=last_loss, open_symbols=opens,
        )


FIXED_TARGET_SETUPS = {"J: ceiling target"}
# The bot's own strategies, whose targets may be widened for fees. Manual trades ("M: ..."),
# TradingView alerts and chart-level targets (J) keep the target they were given.
WIDENABLE_SETUPS = set("ABCEFGHIK")


class RiskManager:
    def __init__(self, cfg: RiskConfig | None = None):
        self.cfg = cfg or RiskConfig()

    # --- day-level gates ---------------------------------------------------
    def account_blocks(self, s: AccountState, now: datetime) -> list[str]:
        c = self.cfg
        out = []
        if s.killed_reason:
            out.append(f"kill switch: {s.killed_reason}")
        if s.trades_today >= c.max_trades_per_day:
            out.append(f"{s.trades_today} trades today (max {c.max_trades_per_day})")
        if s.losses_today >= c.max_losses_per_day:
            out.append(f"{s.losses_today} losing trades today (max {c.max_losses_per_day})")
        if s.day_pnl <= -c.daily_loss_limit * s.day_start_equity:
            out.append(f"daily loss {s.day_pnl:.2f} hit the {c.daily_loss_limit:.1%} limit")
        if c.daily_loss_dollars is not None and s.day_pnl <= -c.daily_loss_dollars:
            out.append(f"down ${-s.day_pnl:,.2f} today: done for the day (limit ${c.daily_loss_dollars:,.0f})")
        if c.daily_goal_dollars is not None and s.day_pnl >= c.daily_goal_dollars:
            out.append(f"up ${s.day_pnl:,.2f} today: daily goal ${c.daily_goal_dollars:,.0f} hit, done for the day")
        if s.week_pnl <= -c.weekly_loss_limit * s.week_start_equity:
            out.append(f"weekly loss {s.week_pnl:.2f} hit the {c.weekly_loss_limit:.0%} limit")
        if s.equity <= s.peak_equity * (1 - c.max_drawdown):
            out.append(f"drawdown from peak beyond {c.max_drawdown:.0%}: review journal, restart at half size")
        if len(s.open_symbols) >= c.max_open_positions:
            out.append(f"{len(s.open_symbols)} positions open (max {c.max_open_positions})")
        if (
            s.consecutive_losses >= c.tilt_losses_in_row
            and s.last_loss_at
            and now - s.last_loss_at < timedelta(minutes=c.tilt_cooldown_minutes)
        ):
            mins = c.tilt_cooldown_minutes - (now - s.last_loss_at).total_seconds() / 60
            out.append(f"tilt check: {s.consecutive_losses} losses in a row, {mins:.0f} min break left")
        return out

    def _time_blocks(self, sig: Signal, now: datetime) -> list[str]:
        c = self.cfg
        et = now.astimezone(ET)
        hm = et.strftime("%H:%M")
        if sig.asset_class is AssetClass.STOCK:
            if et.weekday() >= 5:
                return ["stock market closed (weekend)"]
            if not is_trading_day(et.date()):
                return ["stock market closed (NYSE holiday)"]
            # On 1pm early-close days the whole session plan moves 3 hours earlier.
            entry_end = shift_for_early_close(c.stock_entry_end_et, et.date())
            if not (c.stock_entry_start_et <= hm <= entry_end):
                return [f"stock entries only {c.stock_entry_start_et}-{entry_end} ET (now {hm})"]
            exit_by = shift_for_early_close(sig.exit_by_et, et.date()) if sig.exit_by_et else None
            if exit_by and hm >= exit_by:
                return [f"{sig.setup} window ends {exit_by} ET"]
        elif c.crypto_window_et:
            start, end = c.crypto_window_et
            if not (start <= hm <= end):
                return [f"outside crypto session window {start}-{end} ET"]
        return []

    # --- the check -----------------------------------------------------------
    def apply_stop_floor(self, sig: Signal) -> tuple[Signal, str | None]:
        """Explore profile: widen a too-tight stop to the floor and rescale the target to 2R."""
        floors = self.cfg.stop_floor_pct
        if not floors or not (0 < (sig.stop or 0) < sig.entry):
            return sig, None
        floor = floors.get(sig.asset_class)
        if not floor or (sig.entry - sig.stop) / sig.entry >= floor:
            return sig, None
        nd = 2 if sig.asset_class is AssetClass.STOCK else 8
        stop = round(sig.entry * (1 - floor), nd)
        target = round(max(sig.target2 or 0.0, sig.entry + 2 * (sig.entry - stop)), nd)
        if sig.setup in FIXED_TARGET_SETUPS and sig.target2:
            target = sig.target2   # the target is a chart level (e.g. the average ceiling): keep it
        note = f"stop widened from {sig.stop:g} to {stop:g} ({floor:.2%} floor)"
        return replace(sig, stop=stop, target2=target), note

    def net_reward_risk_needed(self, asset: AssetClass) -> float:
        """Reward:risk a target must reach after round-trip fees (0 = only has to beat fees)."""
        c = self.cfg
        net = c.min_net_reward_risk
        if isinstance(net, dict):
            net = net.get(asset)
        return c.min_reward_risk if net is None else net

    def widen_target_for_fees(self, sig: Signal) -> tuple[Signal, str | None]:
        """Explore profile: push a strategy's final target out until it is worth the required R
        after round-trip fees (fees are added to the reward and to the risk). Chart-level targets
        (J's average ceiling) are kept as they are and must qualify on their own."""
        letter = sig.setup[:1] if sig.setup[1:2] == ":" else ""
        if not self.cfg.widen_targets_for_fees or letter not in WIDENABLE_SETUPS or sig.setup in FIXED_TARGET_SETUPS:
            return sig, None
        need, rate = self.net_reward_risk_needed(sig.asset_class), self.fee_rate(sig.asset_class)
        if need <= 0 or rate <= 0 or not (0 < (sig.stop or 0) < sig.entry):
            return sig, None
        fee = 2 * rate * sig.entry
        want = sig.entry + fee + need * (sig.entry - sig.stop + fee)
        old = sig.target2 if sig.target2 is not None else sig.target1
        if old is not None and old >= want:
            return sig, None
        nd = 2 if sig.asset_class is AssetClass.STOCK else 8
        target = math.ceil(want * 10 ** nd) / 10 ** nd
        return replace(sig, target2=target), f"target widened from {old:g} to {target:g} ({need:g}R after fees)"

    def evaluate(self, sig: Signal, s: AccountState, now: datetime | None = None) -> Decision:
        c = self.cfg
        now = now or datetime.now(timezone.utc)
        blocks: list[str] = []
        sig, floor_note = self.apply_stop_floor(sig)
        sig, widen_note = self.widen_target_for_fees(sig)

        d = sig.direction
        if sig.side not in ("BUY", "SELL"):
            blocks.append(f"unknown side {sig.side!r}")
        elif sig.side == "SELL" and not (c.allow_shorts and sig.asset_class is AssetClass.STOCK):
            blocks.append("shorts are off for this profile (long-only)")
        if sig.asset_class is not s.asset_class:
            blocks.append(f"{sig.asset_class.value} signal sent to {s.account} account")
        risk = d * (sig.entry - (sig.stop or 0.0))
        if sig.stop is None or sig.stop <= 0 or risk <= 0:
            blocks.append("no valid stop " + ("above" if d < 0 else "below") + " entry (stop comes before entry)")
        elif risk / sig.entry < c.min_stop_distance_pct:
            blocks.append("stop is too close to entry to be real")
        if sig.stop and sig.stop > 0 and risk > 0:
            tol = 1e-6 * sig.entry
            target = sig.target2 if sig.target2 is not None else sig.target1
            reward = d * (target - sig.entry)
            if reward < c.min_reward_risk * risk - tol:
                blocks.append(f"final target below {c.min_reward_risk:g}R")
            else:
                # Fees count: reward and risk measured after round-trip fees.
                fee = 2 * self.fee_rate(sig.asset_class) * sig.entry
                net_rr = (reward - fee) / (risk + fee)
                need = self.net_reward_risk_needed(sig.asset_class)
                if net_rr < need - 1e-6 or (need <= 0 and net_rr <= 0):
                    blocks.append(
                        f"after fees reward:risk is {net_rr:.2f} (need {'>' if need <= 0 else ''}{need:g}); "
                        f"stop too tight for {self.fee_rate(sig.asset_class):.2%}/side fees"
                    )

        if sig.asset_class is AssetClass.STOCK:
            if not (c.stock_min_price <= sig.entry <= c.stock_max_price):
                blocks.append(f"price {sig.entry} outside ${c.stock_min_price:.0f}-${c.stock_max_price:.0f} universe")
        elif c.crypto_universe and sig.symbol.upper() not in c.crypto_universe:
            blocks.append(f"{sig.symbol} not in crypto universe {sorted(c.crypto_universe)}")
        if sig.symbol.upper() in {x.upper() for x in s.open_symbols}:
            blocks.append(f"already in {sig.symbol}")

        blocks += self._time_blocks(sig, now)
        blocks += self.account_blocks(s, now)
        if blocks:
            return Decision(False, blocks)

        plan = self.size(sig, s.equity)
        if plan.quantity <= 0:
            return Decision(False, ["position size rounds to zero at this risk and cap"])
        head = f"all {len(self.rule_names())} rules pass" + (f" ({c.profile} profile)" if c.profile != "strict" else "")
        notes = [n for n in (floor_note, widen_note) if n]
        return Decision(True, [head] + notes + plan.notes, plan)

    def day_limit_hit(self, s: AccountState) -> bool:
        """After a trade closes: should the kill switch go on for the rest of the day?"""
        c = self.cfg
        if c.daily_loss_dollars is not None and s.day_pnl <= -c.daily_loss_dollars:
            return True
        return s.day_pnl <= -c.daily_loss_limit * s.day_start_equity or s.losses_today >= c.max_losses_per_day

    def fee_rate(self, asset: AssetClass) -> float:
        return self.cfg.crypto_fee_rate if asset is AssetClass.CRYPTO else self.cfg.stock_fee_rate

    def size(self, sig: Signal, equity: float) -> OrderPlan:
        """Size from the stop, then cap by max position size. Round down, never up."""
        c = self.cfg
        fee_rate = self.fee_rate(sig.asset_class)
        budget = c.risk_dollars if c.risk_dollars is not None else c.risk_per_trade * equity
        dist = abs(sig.entry - sig.stop)
        per_unit = dist + 2 * fee_rate * sig.entry  # round-trip fees count against risk
        raw = budget / per_unit
        cap = c.max_position_pct[sig.asset_class] * equity / sig.entry
        if c.max_position_dollars is not None:
            cap = min(cap, c.max_position_dollars / sig.entry)
        qty = min(raw, cap)
        notes = [f"risk budget ${budget:.2f}" + ("" if c.risk_dollars is not None else f" ({c.risk_per_trade:.1%})")]
        if cap < raw:
            notes.append(f"capped at ${cap * sig.entry:,.0f} position (risk ${dist * math.floor(cap):,.0f} instead)"
                         if c.max_position_dollars is not None
                         else f"capped at {c.max_position_pct[sig.asset_class]:.0%} of account")
        if sig.asset_class is AssetClass.STOCK:
            qty = float(math.floor(qty))
        else:
            qty = math.floor(qty * 1e6) / 1e6
        fees = 2 * fee_rate * sig.entry * qty
        return OrderPlan(
            signal=sig, quantity=qty, risk_dollars=round(dist * qty + fees, 2),
            notional=round(qty * sig.entry, 2), est_fees=round(fees, 2), notes=notes,
        )

    @staticmethod
    def rule_names() -> list[str]:
        return [
            "long only (shorts if the profile allows)", "stop on the losing side of entry", "2R minimum", "2R after fees", "universe", "no duplicate symbol",
            "session time", "kill switch", "trades/day", "losses/day", "daily loss", "weekly loss",
            "drawdown", "max open positions", "tilt cooldown",
        ]


class TrendRiskManager:
    """Gate for Setup D, the daily trend sleeves.

    The day-trading rules (2R targets, 4 trades a day, entry windows, tilt) don't fit a
    position held for weeks, so the sleeves get their own, simpler rules. What stays
    non-negotiable: long only, a real stop below entry, a fixed universe, the kill switch,
    a daily loss limit and a drawdown limit.
    """

    def __init__(self, cfg: TrendRiskConfig | None = None):
        self.cfg = cfg or TrendRiskConfig()

    def fee_rate(self, asset: AssetClass) -> float:
        return self.cfg.crypto_fee_rate if asset is AssetClass.CRYPTO else self.cfg.stock_fee_rate

    def disaster_stop(self, asset: AssetClass, price: float) -> float:
        return price * (1 - self.cfg.disaster_stop_pct[asset])

    def account_blocks(self, s: AccountState, now: datetime) -> list[str]:
        c = self.cfg
        out = []
        if s.killed_reason:
            out.append(f"kill switch: {s.killed_reason}")
        if s.day_pnl <= -c.daily_loss_limit * s.day_start_equity:
            out.append(f"daily loss {s.day_pnl:.2f} hit the {c.daily_loss_limit:.0%} trend limit")
        if s.equity <= s.peak_equity * (1 - c.max_drawdown):
            out.append(f"trend drawdown beyond {c.max_drawdown:.0%}: paused for review")
        if len(s.open_symbols) >= c.max_open_positions:
            out.append(f"{len(s.open_symbols)} positions open (max {c.max_open_positions})")
        return out

    def day_limit_hit(self, s: AccountState) -> bool:
        return s.day_pnl <= -self.cfg.daily_loss_limit * s.day_start_equity

    def evaluate(self, sig: Signal, s: AccountState, now: datetime | None = None) -> Decision:
        now = now or datetime.now(timezone.utc)
        blocks: list[str] = []
        if sig.side != "BUY":
            blocks.append("long-only")
        if sig.asset_class is not s.asset_class:
            blocks.append(f"{sig.asset_class.value} signal sent to {s.account} account")
        if sig.stop is None or sig.stop <= 0 or sig.stop >= sig.entry:
            blocks.append("no valid stop below entry")
        if sig.symbol.upper() not in self.cfg.universe:
            blocks.append(f"{sig.symbol} not in trend universe {sorted(self.cfg.universe)}")
        if sig.symbol.upper() in {x.upper() for x in s.open_symbols}:
            blocks.append(f"already in {sig.symbol} (scale with the trend runner, not a new trade)")
        if not sig.target_notional or sig.target_notional <= 0:
            blocks.append("trend entries need a target_notional")
        if sig.asset_class is AssetClass.STOCK and not is_stock_market_open(now):
            blocks.append("stock market closed")
        blocks += self.account_blocks(s, now)
        if blocks:
            return Decision(False, blocks)
        plan = self.size(sig, s.equity)
        if plan.quantity <= 0:
            return Decision(False, ["position size rounds to zero"])
        return Decision(True, ["trend rules pass"] + plan.notes, plan)

    def size(self, sig: Signal, equity: float) -> OrderPlan:
        cap = self.cfg.max_position_pct * equity
        notional = min(sig.target_notional or 0.0, cap)
        qty = notional / sig.entry
        qty = float(math.floor(qty)) if sig.asset_class is AssetClass.STOCK else math.floor(qty * 1e6) / 1e6
        fee_rate = self.fee_rate(sig.asset_class)
        fees = 2 * fee_rate * sig.entry * qty
        notes = [f"target exposure ${sig.target_notional:,.2f}"]
        if notional < (sig.target_notional or 0):
            notes.append(f"capped at {self.cfg.max_position_pct:.0%} of account")
        return OrderPlan(signal=sig, quantity=qty, risk_dollars=round((sig.entry - sig.stop) * qty + fees, 2),
                         notional=round(qty * sig.entry, 2), est_fees=round(fees, 2), notes=notes)
