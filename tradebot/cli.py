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
from .config import RiskConfig, env_float, load_dotenv
from .engine import bar_close, scan_crypto, scan_stock, trade_card
from .gateway import OrderGateway
from .journal import MISTAKE_TAGS, Journal
from .models import AssetClass, OrderPlan
from .risk import RiskManager

CRYPTO_DEFAULT = ["BTC-USD", "ETH-USD", "SOL-USD"]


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


def _gateway(asset: AssetClass, broker_name: str, auto: bool, j: Journal) -> OrderGateway:
    risk = RiskManager(RiskConfig())
    if asset is AssetClass.CRYPTO:
        broker = CoinbaseBroker(dry_run=True, fee_rate=risk.cfg.crypto_fee_rate)
        equity, account, ttl = env_float("CRYPTO_PAPER_EQUITY", 3000), "coinbase", 30
    else:
        if broker_name == "webull":
            from .brokers.webull_sandbox import WebullSandboxBroker
            broker = WebullSandboxBroker()
        else:
            broker = PaperBroker("webull-paper")
        equity, account, ttl = env_float("STOCK_PAPER_EQUITY", 10000), "webull", 10
    return OrderGateway(account, asset, broker, j, equity, risk,
                        approver=None if auto else _prompt_approver(ttl),
                        who="Claude (paper autopilot)" if auto else "Claude (approved)")


# --- commands ---------------------------------------------------------------
def cmd_scan(a) -> int:
    j = _journal()
    if a.market == "crypto":
        from .data import CoinbasePublicData
        data = CoinbasePublicData()
        gw = _gateway(AssetClass.CRYPTO, "paper", True, j)
        for sym in a.symbols or CRYPTO_DEFAULT:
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


def cmd_run(a) -> int:
    j = _journal()
    asset = AssetClass.CRYPTO if a.market == "crypto" else AssetClass.STOCK
    gw = _gateway(asset, a.broker, a.auto, j)
    print(f"Running {a.market} on {gw.broker.name} ({gw.broker.mode}); "
          f"{'paper autopilot' if a.auto else 'every entry needs your y/N'}. Ctrl-C to stop.")
    if asset is AssetClass.CRYPTO:
        from .data import CoinbasePublicData
        data = CoinbasePublicData()
        symbols = a.symbols or CRYPTO_DEFAULT
    else:
        from .data.stocks import stock_bars
        symbols = a.symbols
        if not symbols:
            print("give stock symbols")
            return 2
    seen: dict[str, datetime] = {}
    while True:
        now = datetime.now(timezone.utc)
        for sym in symbols:
            try:
                if asset is AssetClass.CRYPTO:
                    m5 = data.bars(sym, 5, 300)
                    results = scan_crypto(sym, m5, data.bars(sym, 15, 20), data.bars(sym, 60, 100))
                else:
                    m5 = stock_bars(sym)
                    results = scan_stock(sym, m5)
            except Exception as e:  # network hiccup: skip this round
                print(f"{now:%H:%M} {sym}: data error {e}")
                continue
            if not m5 or seen.get(sym) == m5[-1].ts:
                continue
            seen[sym] = m5[-1].ts
            for act in gw.on_bar(sym, m5[-1], bar_close(m5[-1])):
                print(f"{now:%H:%M} {act}")
            for _, sig, _why in results:
                if sig:
                    d = gw.submit(sig, now)
                    print(trade_card(sig, d))
        if a.once:
            return 0
        time.sleep(a.interval)


def cmd_backtest(a) -> int:
    from .data import load_csv
    bars = load_csv(a.csv)
    asset = AssetClass(a.asset)
    j = Journal(":memory:")
    risk = RiskManager(RiskConfig())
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
            followed_rules=not a.broke_rules, mistake_tag=a.mistake, note=a.note,
        )
        t = j.get(tid)
        print(f"logged #{tid}: {t['symbol']} {t['setup']} P&L ${t['pnl']:.2f} = {t['r_multiple']:+.2f}R")
    return 0


def cmd_status(a) -> int:
    j = _journal()
    now = datetime.now(timezone.utc)
    for asset in (AssetClass.STOCK, AssetClass.CRYPTO):
        gw = _gateway(asset, "paper", True, j)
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
        _gateway(asset, "paper", True, j).kill(a.reason)
    print("kill switch on for today (both accounts). Close open paper positions with your next run.")
    return 0


def cmd_webull_check(a) -> int:
    from .brokers.webull_sandbox import WebullSandboxBroker
    print(WebullSandboxBroker().accounts())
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
    r.add_argument("market", choices=["crypto", "stocks"])
    r.add_argument("symbols", nargs="*")
    r.add_argument("--auto", action="store_true", help="paper autopilot (rulebook stage 1): no y/N prompt")
    r.add_argument("--broker", choices=["paper", "webull"], default="paper",
                   help="stocks only: local paper sim or Webull sandbox")
    r.add_argument("--interval", type=int, default=60)
    r.add_argument("--once", action="store_true")
    r.set_defaults(fn=cmd_run)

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
    ja.add_argument("--account")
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
    w = sub.add_parser("webull-check", help="list Webull sandbox accounts (tests your keys)")
    w.set_defaults(fn=cmd_webull_check)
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
