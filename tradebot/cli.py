"""tradebot command line. Run `tradebot -h`."""
from __future__ import annotations

import argparse
import os
import sys
import threading
import time
from datetime import datetime, timezone

from .brokers import PaperBroker
from .brokers.coinbase import CoinbaseBroker
from .config import env_float, load_dotenv, risk_config_from_env
from .engine import bar_close, enabled_setups, scan_crypto, scan_stock, trade_card
from .gateway import OrderGateway
from .journal import MISTAKE_TAGS, Journal
from .models import AssetClass, OrderPlan
from .risk import RiskManager, TrendRiskManager

CRYPTO_DEFAULT = ["BTC-USD", "ETH-USD", "SOL-USD"]


def crypto_coins() -> list[str]:
    """The crypto autopilot's coins when no symbols are given: TRADEBOT_CRYPTO_COINS, else CRYPTO_DEFAULT."""
    raw = os.environ.get("TRADEBOT_CRYPTO_COINS", "").replace(",", " ").split()
    return [c.upper() for c in raw] or list(CRYPTO_DEFAULT)


def _journal() -> Journal:
    return Journal(os.environ.get("TRADEBOT_JOURNAL", "journal.db"))


def _prompt_approver(timeout_min: float):
    """Ask Matthew y/n in the terminal. No answer before the card expires = no trade."""

    def approve(plan: OrderPlan) -> bool:
        print(f"\nApprove {plan.signal.symbol} {plan.signal.setup} x{plan.quantity:g}? "
              f"[y/N] (expires in {timeout_min:g} min): ", end="", flush=True)
        ans: list[str] = []
        t = threading.Thread(target=lambda: ans.append(sys.stdin.readline()), daemon=True)
        t.start()
        t.join(timeout_min * 60)
        ok = bool(ans) and ans[0].strip().lower() in ("y", "yes")
        print("approved" if ok else "skipped")
        return ok

    return approve


def _trade_alert():
    """Discord/ntfy alert on every paper entry and exit (TRADE_ALERTS=0 turns it off)."""
    if os.environ.get("TRADE_ALERTS", "1").strip() == "0":
        return None
    n = _notifier()
    return n.send if n.enabled else None


def _gateway(asset: AssetClass, broker_name: str | None, auto: bool, j: Journal, alert=None,
             account: str | None = None, risk_cfg=None) -> OrderGateway:
    risk = RiskManager(risk_cfg or risk_config_from_env())
    if asset is AssetClass.CRYPTO:
        broker = CoinbaseBroker(dry_run=True, fee_rate=risk.cfg.crypto_fee_rate)
        equity, account, ttl = env_float("CRYPTO_PAPER_EQUITY", 3000), account or "coinbase", 30
    else:
        # None = TRADEBOT_STOCK_BROKER from .env (paper | alpaca | webull), so the
        # autopilot and the manual buy/sell/close commands always share one broker.
        broker_name = broker_name or os.environ.get("TRADEBOT_STOCK_BROKER", "paper").strip() or "paper"
        if broker_name == "webull":
            from .brokers.webull_sandbox import WebullSandboxBroker
            broker = WebullSandboxBroker()
        elif broker_name == "alpaca":
            from .brokers.alpaca_paper import AlpacaPaperBroker
            # the gateway watches stops itself (every bar), so no resting stop order
            # can hold shares or outlive a restart and fight the gateway's own exit
            broker = AlpacaPaperBroker("webull-alpaca", server_stops=False)
        else:
            broker = PaperBroker("webull-paper")
        equity, ttl = env_float("STOCK_PAPER_EQUITY", 10000), 10
        account = account or "webull"
    return OrderGateway(account, asset, broker, j, equity, risk,
                        approver=None if auto else _prompt_approver(ttl),
                        who="Claude (paper autopilot)" if auto else "Claude (approved)", alert=alert)


# --- commands ---------------------------------------------------------------
TREND_ACCOUNTS = {"trend-crypto": (AssetClass.CRYPTO, "TREND_CRYPTO_PAPER_EQUITY", 4000.0),
                  "trend-stock": (AssetClass.STOCK, "TREND_STOCK_PAPER_EQUITY", 6000.0)}


def _notifier():
    from .notify import Notifier
    return Notifier(os.environ.get("NOTIFY_URL", ""))


def _trend_broker(account: str, asset: AssetClass, risk, broker_name: str):
    if broker_name == "alpaca":
        from .brokers.alpaca_paper import AlpacaPaperBroker
        return AlpacaPaperBroker(f"{account}-alpaca")
    return PaperBroker(f"{account}-paper", fee_rate=risk.fee_rate(asset))


def _trend_runners(j: Journal, alert=None, broker_name: str | None = None):
    """One paper account per market for Setup D, each with its own gateway and limits.

    broker: "paper" (local simulation, default) or "alpaca" (Alpaca PAPER account);
    set TRADEBOT_TREND_BROKER in .env or pass --broker. TRADEBOT_TREND=off runs no trend accounts.
    """
    if os.environ.get("TRADEBOT_TREND", "on").strip().lower() in ("off", "0", "false", "no"):
        return []
    broker_name = broker_name or os.environ.get("TRADEBOT_TREND_BROKER", "paper")
    from .trend import DEFAULT_SLEEVES, TrendRunner
    runners = []
    for account, sleeves in DEFAULT_SLEEVES.items():
        asset, env, default = TREND_ACCOUNTS[account]
        risk = TrendRiskManager()
        broker = _trend_broker(account, asset, risk, broker_name)
        gw = OrderGateway(account, asset, broker, j, env_float(env, default), risk,
                          who="trend runner", alert=alert)
        runners.append(TrendRunner(gw, sleeves))
    return runners


def cmd_scan(a) -> int:
    j = _journal()
    if a.market == "crypto":
        from .data import CoinbasePublicData
        data = CoinbasePublicData()
        gw = _gateway(AssetClass.CRYPTO, "paper", True, j)
        for sym in a.symbols or crypto_coins():
            m5, m15, h1 = data.bars(sym, 5, 300), data.bars(sym, 15, 20), data.bars(sym, 60, 100)
            _print_scan(sym, scan_crypto(sym, m5, m15, h1), gw)
    else:
        from .data.stocks import stock_bars
        if not a.symbols:
            print("give stock symbols, e.g. tradebot scan stocks AAPL NVDA")
            return 2
        gw = _gateway(AssetClass.STOCK, "paper", True, j)
        spy = stock_bars("SPY")
        for sym in a.symbols:
            _print_scan(sym, scan_stock(sym, stock_bars(sym), spy), gw)
    return 0


def _print_scan(sym, results, gw: OrderGateway) -> None:
    for name, sig, why in results:
        if sig:
            print(trade_card(sig, gw.check(sig)))
        else:
            print(f"  {sym:9} {name:18} skip: {why}")


def cmd_run_spyday(a) -> int:
    """SPY-only day trader with longs and shorts (risk profile spyday, its own journal account)."""
    from .config import RiskConfig
    from .spyday import SpyDayTrader
    j = _journal()
    os.environ["TRADEBOT_RISK_PROFILE"] = "spyday"
    gw = _gateway(AssetClass.STOCK, a.broker, a.auto, j, alert=_trade_alert() if a.auto else None,
                  account="spyday", risk_cfg=risk_config_from_env())
    assert isinstance(gw.risk.cfg, RiskConfig) and gw.risk.cfg.profile == "spyday"
    gw.base_equity = env_float("SPYDAY_EQUITY", 100_000)   # the Alpaca paper account's size
    trader = SpyDayTrader(gw)
    c = gw.risk.cfg
    print(f"Running on {gw.broker.name} ({gw.broker.mode}); {'paper autopilot' if a.auto else 'every entry needs your y/N'}.")
    print(trader.describe())
    print(f"Risk ${c.risk_dollars:g}/trade, max {c.max_trades_per_day} trades/day, done at "
          f"+${c.daily_goal_dollars:g} / -${c.daily_loss_dollars:g}. Ctrl-C to stop.")
    while True:
        now = datetime.now(timezone.utc)
        try:
            for line in trader.step(now):
                print(f"{now:%H:%M} {line}", flush=True)
        except Exception as e:   # data hiccup: log it, try again next loop
            print(f"{now:%H:%M} spyday error: {type(e).__name__}: {str(e)[:200]}", flush=True)
        if a.once:
            return 0
        time.sleep(a.interval)


def cmd_run_spyswing(a) -> int:
    """SPY RSI(2) swing: long only, bought and sold near the close, held overnight (its own account)."""
    from .config import RiskConfig
    from .spyswing import SpySwingTrader
    j = _journal()
    os.environ["TRADEBOT_RISK_PROFILE"] = "spyswing"
    gw = _gateway(AssetClass.STOCK, a.broker, a.auto, j, alert=_trade_alert() if a.auto else None,
                  account="spyswing", risk_cfg=risk_config_from_env())
    assert isinstance(gw.risk.cfg, RiskConfig) and gw.risk.cfg.profile == "spyswing"
    gw.base_equity = env_float("SPYSWING_EQUITY", 100_000)
    trader = SpySwingTrader(gw)
    c = gw.risk.cfg
    print(f"Running on {gw.broker.name} ({gw.broker.mode}); {'paper autopilot' if a.auto else 'every entry needs your y/N'}.")
    print(trader.describe())
    print(f"Risk ${c.risk_dollars:g} to the safety stop, positions up to ${c.max_position_dollars:,.0f}. "
          f"Decides once a day after 15:55 ET. Ctrl-C to stop.")
    while True:
        now = datetime.now(timezone.utc)
        try:
            for line in trader.step(now):
                print(f"{now:%H:%M} {line}", flush=True)
        except Exception as e:   # data hiccup: log it, try again next loop
            print(f"{now:%H:%M} spyswing error: {type(e).__name__}: {str(e)[:200]}", flush=True)
        if a.once:
            return 0
        time.sleep(a.interval)


def cmd_run(a) -> int:
    from .universe import Universe
    if a.market == "spyday":
        return cmd_run_spyday(a)
    if a.market == "spyswing":
        return cmd_run_spyswing(a)
    j = _journal()
    asset = AssetClass.CRYPTO if a.market == "crypto" else AssetClass.STOCK
    gw = _gateway(asset, a.broker, a.auto, j, alert=_trade_alert() if a.auto else None)
    uni = Universe(a.symbols or (crypto_coins() if asset is AssetClass.CRYPTO else []), a.market,
                   min_volume_usd=env_float("CRYPTO_MIN_VOLUME_USD", 5_000_000))
    if not uni.fixed and not uni.dynamic:
        print("give stock symbols (or activeN, e.g. active15)")
        return 2
    print(f"Running {a.market} on {gw.broker.name} ({gw.broker.mode}); "
          f"{'paper autopilot' if a.auto else 'every entry needs your y/N'}; risk profile {gw.risk.cfg.profile}; "
          f"setups {enabled_setups(asset)}. Ctrl-C to stop.")
    data = None
    if asset is AssetClass.CRYPTO:
        from .data import CoinbasePublicData
        data = CoinbasePublicData()
    else:
        from .data.stocks import stock_bars_many
    seen: dict[str, datetime] = {}
    fired: set = set()
    while True:
        now = datetime.now(timezone.utc)
        scan_syms = uni.symbols()
        # Also manage open trades in this account (e.g. a manual `tradebot buy`) that aren't scanned.
        open_syms = [t["symbol"] for t in j.open_trades(gw.account)]
        all_syms = scan_syms + [s for s in open_syms if s not in scan_syms]
        batch = {} if data else stock_bars_many(all_syms)
        for sym in all_syms:
            scan = sym in scan_syms
            try:
                m5 = data.bars(sym, 5, 300) if data else (batch.get(sym) or [])
                if not m5 or seen.get(sym) == m5[-1].ts:
                    continue   # no new closed bar: skip the slower 15m/1h fetches too
                if data:
                    results = scan_crypto(sym, m5, data.bars(sym, 15, 200), data.bars(sym, 60, 200)) if scan else []
                else:
                    results = scan_stock(sym, m5) if scan else []
            except Exception as e:  # network hiccup or odd symbol: skip this round
                print(f"{now:%H:%M} {sym}: data error {e}")
                continue
            seen[sym] = m5[-1].ts
            if sym in open_syms:
                j.set_mark(gw.account, sym, m5[-1].close, bar_close(m5[-1]))
            for act in gw.on_bar(sym, m5[-1], bar_close(m5[-1])):
                print(f"{now:%H:%M} {act}")
            for _, sig, _why in results:
                if sig:
                    key = (sym, sig.setup, sig.ts)
                    if key in fired:   # a 15-min signal is seen on three 5-min loops: act once
                        continue
                    fired.add(key)
                    d = gw.submit(sig, now)
                    print(trade_card(sig, d))
        if a.once:
            return 0
        time.sleep(a.interval)


def _last_price(asset: AssetClass, symbol: str) -> float:
    if asset is AssetClass.CRYPTO:
        from .data import CoinbasePublicData
        return CoinbasePublicData().last_price(symbol)
    from .alpaca import AlpacaClient
    if AlpacaClient.configured():
        return AlpacaClient().stock_latest_price(symbol)
    from .data.stocks import stock_bars
    return stock_bars(symbol)[-1].close


def cmd_buy(a) -> int:
    """Manual paper entry (Freqtrade's forcebuy): your symbol, your stop and target, through the risk gate."""
    from .models import Signal
    asset = AssetClass.CRYPTO if a.market == "crypto" else AssetClass.STOCK
    sym = a.symbol.upper()
    price = a.price if a.price else _last_price(asset, sym)
    if not price or price != price:
        print(f"no price for {sym}")
        return 2
    nd = 2 if asset is AssetClass.STOCK else 8
    stop = a.stop if a.stop is not None else price * (1 - a.stop_pct / 100)
    r = price - stop
    target = a.target if a.target is not None else price + a.target_r * r
    sig = Signal(sym, asset, "M: manual", round(price, nd), round(stop, nd), target2=round(target, nd),
                 ts=datetime.now(timezone.utc), reason=a.note or "manual paper trade",
                 time_stop_hours=a.hours)
    j = _journal()
    gw = _gateway(asset, None, True, j, alert=_trade_alert())
    d = gw.submit(sig, who="Matthew (manual paper)")
    print(trade_card(d.plan.signal if d.plan else sig, d))
    if d.approved:
        print("The running autopilot for this market manages the exit (stop, target, trailing stop).")
    return 0 if d.approved else 1


def cmd_sell(a) -> int:
    """Manual paper exit (Freqtrade's forceexit) at the current price."""
    j = _journal()
    t = j.get(a.trade_id)
    if not t or t["status"] != "open":
        print(f"trade #{a.trade_id} is not open")
        return 2
    accounts = {"coinbase": AssetClass.CRYPTO, "webull": AssetClass.STOCK}
    if t["account"] not in accounts:
        print(f"trade #{a.trade_id} is on {t['account']}; manual sell covers the day-trading accounts only")
        return 2
    asset = accounts[t["account"]]
    gw = _gateway(asset, None, True, j, alert=_trade_alert())
    price = a.price if a.price else _last_price(asset, t["symbol"])
    print(gw.reduce(t["id"], t["remaining_qty"], price, a.reason))
    return 0


def cmd_positions(a) -> int:
    j = _journal()
    rows = [t for acct in ("coinbase", "webull") for t in j.open_trades(acct)]
    if not rows:
        print("no open day-trading positions")
        return 0
    print(f"{'id':>4} {'account':9} {'symbol':10} {'setup':22} {'qty':>12} {'entry':>12} {'stop':>12} {'target':>12}")
    for t in rows:
        print(f"{t['id']:4d} {t['account']:9} {t['symbol']:10} {t['setup'][:22]:22} {t['remaining_qty']:12g} "
              f"{t['entry']:12g} {t['stop']:12g} {(t['target2'] or 0):12g}")
    return 0


def _history_bars(asset: AssetClass, symbol: str, days: int) -> list:
    """5-minute bars for the last `days` days: Coinbase public candles (crypto) or Alpaca IEX (stocks)."""
    if asset is AssetClass.CRYPTO:
        from .data import CoinbasePublicData
        data = CoinbasePublicData()
        end = datetime.now(timezone.utc)
        out: dict = {}
        need = days * 288
        while len(out) < need:
            chunk = data.bars(symbol, 5, 300, end=end)
            if not chunk:
                break
            for b in chunk:
                out[b.ts] = b
            end = chunk[0].ts
            time.sleep(0.15)   # polite to the public API
        return [out[k] for k in sorted(out)][-need:]
    from .alpaca import AlpacaClient
    from .data.stocks import _alpaca_bars
    return _alpaca_bars(symbol, 5, days, AlpacaClient())


def cmd_backtest_history(a) -> int:
    """Download recent 5-minute history and run every enabled setup through the real gateway
    (Freqtrade-style backtest). Uses an in-memory journal: your real journal is never touched."""
    asset = AssetClass.CRYPTO if a.market == "crypto" else AssetClass.STOCK
    if a.setups:
        os.environ["TRADEBOT_SETUPS"] = a.setups
        os.environ["TRADEBOT_CRYPTO_SETUPS"] = a.setups   # an explicit --setups wins for crypto too
    if a.profile:
        os.environ["TRADEBOT_RISK_PROFILE"] = a.profile
    risk = RiskManager(risk_config_from_env())
    eq = env_float("CRYPTO_PAPER_EQUITY" if asset is AssetClass.CRYPTO else "STOCK_PAPER_EQUITY",
                   3000 if asset is AssetClass.CRYPTO else 10000)
    j = Journal(":memory:")
    gw = OrderGateway("backtest", asset, PaperBroker("bt", fee_rate=risk.fee_rate(asset)), j, eq, risk)
    setups = enabled_setups(asset)
    print(f"backtest {a.market} {a.symbols} last {a.days}d, profile {risk.cfg.profile}, setups {setups}")
    for sym in a.symbols:
        bars = _history_bars(asset, sym.upper(), a.days)
        print(f"  {sym}: {len(bars)} bars", flush=True)
        warm = 80 if asset is AssetClass.STOCK else 300
        fired: set = set()
        for i in range(warm, len(bars)):
            window = bars[max(0, i - (600 if asset is AssetClass.STOCK else 1500)): i + 1]
            now = bar_close(bars[i])
            gw.on_bar(sym.upper(), bars[i], now)
            res = (scan_crypto(sym.upper(), window, setups=setups) if asset is AssetClass.CRYPTO
                   else scan_stock(sym.upper(), window, setups=setups))
            for _, sig, _ in res:
                if sig and (sig.setup, sig.ts) not in fired:
                    fired.add((sig.setup, sig.ts))
                    gw.submit(sig, now)
    _print_stats(j)
    return 0


def cmd_backtest(a) -> int:
    from .data import load_csv
    bars = load_csv(a.csv)
    asset = AssetClass(a.asset)
    j = Journal(":memory:")
    risk = RiskManager(risk_config_from_env())
    eq = env_float("CRYPTO_PAPER_EQUITY" if asset is AssetClass.CRYPTO else "STOCK_PAPER_EQUITY",
                   3000 if asset is AssetClass.CRYPTO else 10000)
    fee = risk.cfg.crypto_fee_rate if asset is AssetClass.CRYPTO else 0.0
    gw = OrderGateway("backtest", asset, PaperBroker("bt", fee_rate=fee), j, eq, risk)
    warm = 80 if asset is AssetClass.STOCK else 900
    for i in range(warm, len(bars)):
        window = bars[max(0, i - 900): i + 1]
        now = bar_close(bars[i])
        gw.on_bar(a.symbol, bars[i], now)
        res = scan_crypto(a.symbol, window) if asset is AssetClass.CRYPTO else scan_stock(a.symbol, window)
        for _, sig, _ in res:
            if sig:
                gw.submit(sig, now)
    _print_stats(j)
    return 0


def _print_stats(j: Journal, account: str | None = None) -> None:
    rows = j.stats(account)
    if not rows:
        print("no closed trades yet")
        return
    print(f"{'setup':20} {'n':>4} {'win%':>6} {'avgW R':>7} {'avgL R':>7} {'exp R':>7} {'P&L $':>10}")
    for s in rows:
        print(f"{s.setup:20} {s.trades:4d} {s.win_rate:6.0%} {s.avg_win_r:7.2f} {s.avg_loss_r:7.2f} "
              f"{s.expectancy_r:7.2f} {s.total_pnl:10.2f}")


def cmd_journal(a) -> int:
    j = _journal()
    if a.jcmd == "stats":
        _print_stats(j, a.account)
    elif a.jcmd == "export":
        print(f"wrote {j.export_csv(a.path)} trades to {a.path}")
    elif a.jcmd == "events":
        for e in reversed(j.events(a.account, a.limit)):
            print(e["ts"][:19], e["account"], e["kind"], e["symbol"] or "", e["detail"])
    elif a.jcmd == "add":
        opened = datetime.fromisoformat(a.opened) if a.opened else datetime.now(timezone.utc)
        if opened.tzinfo is None:
            opened = opened.astimezone()
        tid = j.add_manual_trade(
            account=a.account or ("coinbase" if a.asset == "crypto" else "webull"), asset_class=a.asset,
            symbol=a.symbol, setup=a.setup, entry=a.entry, stop=a.stop, exit_price=a.exit, qty=a.qty,
            opened_at=opened, target=a.target, fees=a.fees, who=a.who,
            followed_rules=not a.broke_rules, mistake_tag=a.mistake, note=a.note, side=a.side,
            mode="real" if a.account == "real" else "manual",
        )
        t = j.get(tid)
        print(f"logged #{tid}: {t['symbol']} {t['setup']} P&L ${t['pnl']:.2f} = {t['r_multiple']:+.2f}R")
    return 0


def cmd_status(a) -> int:
    j = _journal()
    now = datetime.now(timezone.utc)
    for asset in (AssetClass.STOCK, AssetClass.CRYPTO):
        gw = _gateway(asset, None, True, j)
        s = gw.state(now)
        blocks = gw.risk.account_blocks(s, now)
        print(f"{s.account:9} equity ${s.equity:,.2f}  day P&L ${s.day_pnl:+.2f}  trades {s.trades_today}/"
              f"{gw.risk.cfg.max_trades_per_day}  losses {s.losses_today}/{gw.risk.cfg.max_losses_per_day}  "
              f"open {list(s.open_symbols)}")
        print("          " + ("CAN TRADE" if not blocks else "BLOCKED: " + "; ".join(blocks)))
    return 0


def cmd_kill(a) -> int:
    j = _journal()
    for asset in (AssetClass.STOCK, AssetClass.CRYPTO):
        _gateway(asset, None, True, j).kill(a.reason)
    for r in _trend_runners(j, broker_name="paper"):
        r.gw.kill(a.reason)
    print("kill switch on for today (all accounts). Open paper positions are closed on their next bar "
          "or daemon step.")
    return 0


def cmd_resume(a) -> int:
    j = _journal()
    gws = {r.gw.account: r.gw for r in _trend_runners(j, broker_name="paper")}
    for asset in (AssetClass.STOCK, AssetClass.CRYPTO):
        gw = _gateway(asset, None, True, j)
        gws[gw.account] = gw
    if a.account not in gws:
        print(f"unknown account {a.account!r}; choose from {sorted(gws)}")
        return 2
    gws[a.account].resume_after_drawdown(a.reason)
    print(f"{a.account}: drawdown peak restarts from today's equity. Rulebook: restart at half size.")
    return 0


def cmd_trend(a) -> int:
    from .daemon import DailyHistory, LiveMarketData
    j = _journal()
    runners = _trend_runners(j, broker_name="paper")   # status only: never needs broker keys
    hist = DailyHistory(LiveMarketData() if a.live else _NoData())
    now = datetime.now(timezone.utc)
    print(f"{'account':13} {'symbol':8} {'rule':40} {'target':>6} {'qty':>12} {'price':>11} {'sleeve $':>10} stop")
    for r in runners:
        closes, prices = {}, {}
        for sym, sl in r.sleeves.items():
            if a.live:
                try:
                    hist.refresh(sym, sl.asset_class, force=True)
                except Exception as e:
                    print(f"  {sym}: live data unavailable ({e}); using saved history")
            closes[sym] = hist.closes_through(sym, "9999")
        for row in r.status(closes, prices):
            print(f"{row['account']:13} {row['symbol']:8} {row['rule']:40} {row['target'] or 0:6.2f} "
                  f"{row['qty']:12g} {row['price']:11,.2f} {row['sleeve_equity'] or 0:10,.2f} {row['stop'] or '-'}")
        s = r.gw.state(now)
        blocks = r.gw.risk.account_blocks(s, now)
        print(f"{'':13} " + ("CAN TRADE" if not blocks else "BLOCKED: " + "; ".join(blocks)))
    print("history ends: " + ", ".join(f"{sym} {hist.last_date(sym)}" for r in runners for sym in r.sleeves))
    return 0


class _NoData:
    def daily_closes(self, symbol, asset_class):
        return []

    def quote(self, symbol, asset_class):
        raise RuntimeError("offline")


def cmd_research(a) -> int:
    from .research import portfolio_study, research
    research.main()
    print()
    portfolio_study.main()
    return 0


def cmd_replay(a) -> int:
    from .replay import replay_snapshot, write_preview
    if os.path.exists(a.journal):
        print(f"{a.journal} already exists; pick a new file so a replay never mixes with real paper trades")
        return 2
    snap = replay_snapshot(a.journal, a.since, a.until,
                           progress=lambda n, t: print(f"  {n}/{t} decisions", end="\r", flush=True))
    e, b = snap["equity"], snap["benchmark"]
    print(f"\nreplay {snap['replay']['since']} -> {snap['replay']['until']}: trend accounts "
          f"${snap['trend_start']:,.0f} -> ${e[-1]['value']:,.0f}; buy and hold -> ${b[-1]['value']:,.0f}; "
          f"{len(snap['trades'])} trades. Journal: {a.journal}")
    if a.html:
        print(f"dashboard preview: {write_preview(snap, a.html)}")
    return 0


def cmd_tunnel(a) -> int:
    """Cloudflare quick tunnel to the webhook-only port, for TradingView alerts."""
    from .tunnel import run
    port = a.port or int(env_float("WEBHOOK_PUBLIC_PORT", 0))
    if not port:
        print("set WEBHOOK_PUBLIC_PORT in .env (e.g. 8788) so the daemon opens its webhook-only port")
        return 2
    n = _notifier()
    return run(port, notify=(lambda text: n.send(text, key=None, wait=True)) if n.enabled else None)


def cmd_cloud_setup(a) -> int:
    """Keys for the online dashboard: adds what's missing to .env, writes the hash for the Netlify site."""
    from pathlib import Path

    from .cloudsync import setup
    root = Path(__file__).resolve().parent.parent
    added = setup(root / ".env", a.url, root / "cloud" / "shared" / "push_hash.mjs")
    print(f"added to .env: {', '.join(added) or 'nothing (already set)'}; wrote cloud/shared/push_hash.mjs")
    print("Your dashboard password is CLOUD_VIEW_PASSWORD in .env; `tradebot cloud-password` copies it.")
    return 0


def cmd_cloud_password(a) -> int:
    """Copy the online dashboard password to the clipboard without showing it."""
    import subprocess
    pw = os.environ.get("CLOUD_VIEW_PASSWORD", "").strip()
    if not pw:
        print("no CLOUD_VIEW_PASSWORD in .env; run `tradebot cloud-setup` first")
        return 2
    subprocess.run(["clip"], input=pw.encode("utf-16-le"), check=True)
    print("Dashboard password copied to the clipboard. Paste it on the sign-in page.")
    return 0


def cmd_cloud_sync(a) -> int:
    from .cloudsync import from_env
    from_env().run_forever()
    return 0


def cmd_daemon(a) -> int:
    import queue
    import signal as _signal

    from .daemon import Daemon, best_market_data
    from .webhook import WebhookServer

    j = _journal()
    notifier = _notifier()
    alerts: queue.Queue = queue.Queue()
    day = {}
    for asset in (AssetClass.STOCK, AssetClass.CRYPTO):
        gw = _gateway(asset, None, True, j)
        gw.alert = lambda text: notifier.send(text, key=None)
        day[asset] = gw
    runners = _trend_runners(j, alert=lambda text: notifier.send(text, key=None), broker_name=a.broker)
    if "spyday" in os.environ.get("TRADEBOT_AUTOPILOTS", ""):
        # the SPY autopilot runs in its own process; this gateway lets the dashboard show its limits
        # and lets the dashboard kill switch reach it
        from .config import RiskConfig
        sgw = _gateway(AssetClass.STOCK, None, True, j, account="spyday", risk_cfg=RiskConfig.spyday())
        sgw.base_equity = env_float("SPYDAY_EQUITY", 100_000)
        sgw.alert = lambda text: notifier.send(text, key=None)
        day["spyday"] = sgw
    if "spyswing" in os.environ.get("TRADEBOT_AUTOPILOTS", ""):
        from .config import RiskConfig
        wgw = _gateway(AssetClass.STOCK, None, True, j, account="spyswing", risk_cfg=RiskConfig.spyswing())
        wgw.base_equity = env_float("SPYSWING_EQUITY", 100_000)
        wgw.alert = lambda text: notifier.send(text, key=None)
        day["spyswing"] = wgw
    desk = None
    manual_syms = [x.strip().upper() for x in os.environ.get("MANUAL_MODE", "").replace("|", ",").split(",") if x.strip()]
    if manual_syms:
        # manual mode: alerts for Matthew, local paper simulator (never the Alpaca account)
        from .brokers import PaperBroker
        from .config import RiskConfig
        from .manual import ACCOUNT, ManualDesk
        mgw = OrderGateway(ACCOUNT, AssetClass.STOCK, PaperBroker("manual-paper"), j,
                           env_float("MANUAL_EQUITY", 25_000), RiskManager(RiskConfig.manual_from_env()),
                           who="Matthew (manual mode)", alert=lambda text: notifier.send(text, key=None))
        desk = ManualDesk(mgw, manual_syms, notify=lambda text: notifier.send(text, key=None))
        day[ACCOUNT] = mgw
        c = mgw.risk.cfg
        print(f"manual mode: alerts for {', '.join(manual_syms)}; ${c.risk_dollars:g} risk, "
              f"done at -${c.daily_loss_dollars:g}, max {c.max_trades_per_day} trades/day (local paper simulator)")
    sync = None
    from .alpaca import AlpacaClient, AlpacaSync
    if AlpacaClient.configured():
        alpaca_accounts = [g.account for g in list(day.values()) + [r.gw for r in runners]
                           if "alpaca" in g.broker.name]
        sync = AlpacaSync(AlpacaClient(), j, alpaca_accounts)
        print(f"Alpaca: stock prices from Alpaca; account check every 5 min "
              f"(accounts checked: {', '.join(alpaca_accounts) or 'none'})")
    else:
        print("Alpaca keys not set: stock prices from yfinance (delayed ~15 min), no broker check")
    from .copytrade import CopyTrader
    from .data.coinbase_public import CoinbasePublicData
    cb = CoinbasePublicData()
    copier = CopyTrader.from_env(day[AssetClass.CRYPTO], crypto_coins(),
                                 quote=lambda s: cb.bars(s, 1, 3)[-1].close,
                                 bars=lambda s, m, n: cb.bars(s, m, n))
    if copier:
        print(f"copy trading (setup K): {'auto, top ' + str(copier.top_n) + ' leaderboard traders' if copier.auto else str(len(copier.fixed)) + ' addresses'}, "
              f"checked every {copier.poll_seconds:g}s, paper account {day[AssetClass.CRYPTO].account}")
    d = Daemon(day, runners, best_market_data(), notifier, alerts=alerts, heartbeat_path=a.heartbeat,
               broker_sync=sync, copier=copier, desk=desk)
    server = None
    secret = os.environ.get("WEBHOOK_SECRET", "")
    if len(secret) < 16:
        print("WEBHOOK_SECRET missing or shorter than 16 characters: TradingView alerts and the "
              "dashboard kill button are refused until you set it in .env")
        secret = ""
    if a.port:
        from .dashboard import page_html
        page = page_html()
        from .live import LiveCharts
        from .spyday_view import SpyChart
        live = LiveCharts(crypto_coins,
                          lambda: [p["symbol"] for p in (d.dashboard_state() or {}).get("positions") or []])
        server = WebhookServer(a.host, a.port, secret, alerts, d.snapshot, state_fn=d.dashboard_state,
                               page_fn=lambda: page, commands=d.commands, live_fn=live.get,
                               spy_fn=SpyChart().get)
        server.start()
        print(f"dashboard: http://{a.host}:{server.port}/   webhook: http://{a.host}:{server.port}/webhook")
    public = None
    public_port = int(env_float("WEBHOOK_PUBLIC_PORT", 0))
    if public_port and secret:
        # Webhook-only listener for a public tunnel (Cloudflare): localhost only, and it serves
        # nothing but POST /webhook (+ a bare /health). No dashboard, prices, controls or state.
        public = WebhookServer("127.0.0.1", public_port, secret, alerts, lambda: {"ok": True})
        public.start()
        print(f"public webhook (for the tunnel): http://127.0.0.1:{public.port}/webhook only")
    stopping = []
    _signal.signal(_signal.SIGTERM, lambda *_: stopping.append(1))
    print(f"daemon running (paper). Trend accounts: {[r.gw.account for r in runners]}. "
          f"Alerts: {'on' if notifier.enabled else 'off (set NOTIFY_URL)'}. Ctrl-C to stop.")
    try:
        if a.once:
            d.step()
        else:
            d.run_forever(a.interval, stop=lambda: bool(stopping))
    finally:
        if server:
            server.stop()
        if public:
            public.stop()
        notifier.send("tradebot daemon stopped", key="stop", wait=True)
    return 0


def cmd_webull_check(a) -> int:
    from .brokers.webull_sandbox import WebullSandboxBroker
    print(WebullSandboxBroker().accounts())
    return 0


def cmd_alpaca_check(a) -> int:
    from .brokers.alpaca_paper import AlpacaPaperBroker
    acct = AlpacaPaperBroker().account()
    for k in ("status", "account_number", "currency", "cash", "buying_power", "equity", "crypto_status",
              "trading_blocked", "pattern_day_trader"):
        if k in acct:
            v = acct[k]
            if k == "account_number":
                v = "..." + str(v)[-4:]
            print(f"{k:20} {v}")
    print("Connected to Alpaca PAPER trading.")
    return 0


def cmd_coinbase_balances(a) -> int:
    for cur, v in CoinbaseBroker().balances().items():
        print(f"{cur:6} {v}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="tradebot", description="Paper trading bot for the Day Trading Rulebook v0.1")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("scan", help="scan for setups and print trade cards (no orders)")
    s.add_argument("market", choices=["crypto", "stocks"])
    s.add_argument("symbols", nargs="*")
    s.set_defaults(fn=cmd_scan)

    r = sub.add_parser("run", help="scan + paper trade in a loop")
    r.add_argument("market", choices=["crypto", "stocks", "spyday", "spyswing"])
    r.add_argument("symbols", nargs="*")
    r.add_argument("--auto", action="store_true", help="paper autopilot (rulebook stage 1): no y/N prompt")
    r.add_argument("--broker", choices=["paper", "alpaca", "webull"], default=None,
                   help="stocks only: local paper sim, Alpaca PAPER, or Webull sandbox "
                        "(default: TRADEBOT_STOCK_BROKER or paper)")
    r.add_argument("--interval", type=int, default=60)
    r.add_argument("--once", action="store_true")
    r.set_defaults(fn=cmd_run)

    by = sub.add_parser("buy", help="manual PAPER entry at the current price, your stop/target (forcebuy)")
    by.add_argument("market", choices=["crypto", "stocks"])
    by.add_argument("symbol")
    by.add_argument("--stop", type=float, help="stop price (default: --stop-pct below the price)")
    by.add_argument("--stop-pct", type=float, default=2.0, help="stop distance in %% (default 2)")
    by.add_argument("--target", type=float, help="target price (default: --target-r times the risk)")
    by.add_argument("--target-r", type=float, default=2.0)
    by.add_argument("--price", type=float, help="assume this entry price instead of the live one")
    by.add_argument("--hours", type=float, help="time stop: close after this many hours")
    by.add_argument("--note", default="")
    by.set_defaults(fn=cmd_buy)
    se = sub.add_parser("sell", help="manual PAPER exit of an open trade at the current price (forceexit)")
    se.add_argument("trade_id", type=int)
    se.add_argument("--price", type=float)
    se.add_argument("--reason", default="manual exit")
    se.set_defaults(fn=cmd_sell)
    po = sub.add_parser("positions", help="open day-trading paper positions with their trade ids")
    po.set_defaults(fn=cmd_positions)

    bh = sub.add_parser("backtest-history", help="download recent 5-min history and backtest every enabled setup")
    bh.add_argument("market", choices=["crypto", "stocks"])
    bh.add_argument("symbols", nargs="+")
    bh.add_argument("--days", type=int, default=14)
    bh.add_argument("--setups", help="letters to test, e.g. EFGHI (default: TRADEBOT_SETUPS / profile)")
    bh.add_argument("--profile", choices=["strict", "explore"], help="risk profile (default: TRADEBOT_RISK_PROFILE)")
    bh.set_defaults(fn=cmd_backtest_history)

    b = sub.add_parser("backtest", help="replay a 5-minute CSV through scanner + gateway")
    b.add_argument("csv")
    b.add_argument("--symbol", required=True)
    b.add_argument("--asset", choices=["stock", "crypto"], required=True)
    b.set_defaults(fn=cmd_backtest)

    jp = sub.add_parser("journal", help="trade journal")
    jsub = jp.add_subparsers(dest="jcmd", required=True)
    js = jsub.add_parser("stats")
    js.add_argument("--account")
    je = jsub.add_parser("export")
    je.add_argument("path", nargs="?", default="journal_export.csv")
    jv = jsub.add_parser("events")
    jv.add_argument("--account")
    jv.add_argument("--limit", type=int, default=30)
    ja = jsub.add_parser("add", help="log a trade you placed by hand")
    ja.add_argument("--asset", choices=["stock", "crypto"], required=True)
    ja.add_argument("--symbol", required=True)
    ja.add_argument("--setup", required=True, help='e.g. "A: ORB", "B: VWAP pullback", "C: Range bounce", "other"')
    ja.add_argument("--entry", type=float, required=True)
    ja.add_argument("--stop", type=float, required=True)
    ja.add_argument("--exit", type=float, required=True)
    ja.add_argument("--qty", type=float, required=True)
    ja.add_argument("--target", type=float)
    ja.add_argument("--fees", type=float, default=0.0)
    ja.add_argument("--opened", help="ISO time, default now")
    ja.add_argument("--account", help='"real" for a real-money trade (kept apart from paper)')
    ja.add_argument("--side", choices=["BUY", "SELL"], default="BUY", help="BUY = long, SELL = short")
    ja.add_argument("--who", default="Matthew")
    ja.add_argument("--broke-rules", action="store_true")
    ja.add_argument("--mistake", default="none", choices=sorted(MISTAKE_TAGS))
    ja.add_argument("--note", default="")
    jp.set_defaults(fn=cmd_journal)

    st = sub.add_parser("status", help="today's limits and whether each account can trade")
    st.set_defaults(fn=cmd_status)
    k = sub.add_parser("kill", help="kill switch: no new entries today")
    k.add_argument("--reason", default="manual kill")
    k.set_defaults(fn=cmd_kill)
    rs = sub.add_parser("resume", help="after a drawdown halt and a journal review: restart the peak")
    rs.add_argument("--account", required=True)
    rs.add_argument("--reason", required=True)
    rs.set_defaults(fn=cmd_resume)
    t = sub.add_parser("trend", help="Setup D daily trend sleeves: targets, positions, limits")
    t.add_argument("--live", action="store_true", help="refresh daily data from the internet first")
    t.set_defaults(fn=cmd_trend)
    rr = sub.add_parser("research", help="re-run the out-of-sample strategy research on data/history")
    rr.set_defaults(fn=cmd_research)
    rp = sub.add_parser("replay", help="replay saved history through the real trend code (stress test/preview)")
    rp.add_argument("--since", default="2023-05-16")
    rp.add_argument("--until")
    rp.add_argument("--journal", default="replay.db", help="a NEW journal file (never your real one)")
    rp.add_argument("--html", help="also write a dashboard page with the results baked in")
    rp.set_defaults(fn=cmd_replay)
    tn = sub.add_parser("tunnel", help="Cloudflare quick tunnel to the webhook-only port (TradingView alerts)")
    tn.add_argument("--port", type=int, default=0, help="local port (default: WEBHOOK_PUBLIC_PORT)")
    tn.set_defaults(fn=cmd_tunnel)
    cs = sub.add_parser("cloud-setup", help="keys for the online dashboard on Netlify (adds them to .env)")
    cs.add_argument("--url", default="https://tradebot-dash.netlify.app")
    cs.set_defaults(fn=cmd_cloud_setup)
    sub.add_parser("cloud-password", help="copy the online dashboard password to the clipboard").set_defaults(
        fn=cmd_cloud_password)
    sub.add_parser("cloud-sync", help="mirror the dashboard to CLOUD_URL and run its button presses").set_defaults(
        fn=cmd_cloud_sync)

    dm = sub.add_parser("daemon", help="24/7 loop: trend sleeves + TradingView webhook + alerts (paper)")
    dm.add_argument("--interval", type=float, default=30.0)
    dm.add_argument("--host", default="127.0.0.1")
    dm.add_argument("--port", type=int, default=8787, help="webhook port; 0 disables the webhook")
    dm.add_argument("--heartbeat", default="heartbeat.json")
    dm.add_argument("--once", action="store_true", help="one step, then exit (for testing)")
    dm.add_argument("--broker", choices=["paper", "alpaca"], default=None,
                    help="trend accounts: local paper sim or your Alpaca paper account "
                         "(default: TRADEBOT_TREND_BROKER or paper)")
    dm.set_defaults(fn=cmd_daemon)
    w = sub.add_parser("webull-check", help="list Webull sandbox accounts (tests your keys)")
    w.set_defaults(fn=cmd_webull_check)
    al = sub.add_parser("alpaca-check", help="show your Alpaca PAPER account (tests your keys)")
    al.set_defaults(fn=cmd_alpaca_check)
    c = sub.add_parser("coinbase-balances", help="read-only Coinbase balances (VIEW key)")
    c.set_defaults(fn=cmd_coinbase_balances)
    return p


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    a = build_parser().parse_args(argv)
    try:
        return a.fn(a)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
