# Trading Bot (paper trading)

A 24/7 trading bot for crypto, stocks, options and futures. It currently trades **paper only**, on
**simulated prices**. Every order, fill, equity snapshot and error is logged to `data/journal.db`.

## Quick start (on your laptop)

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                     # then set WEBHOOK_SECRET
python -m pytest                                         # full test suite
python -m bot.research                                   # strategy research on data_hist/ -> research/results.md
python -m bot sim --days 7                               # fast-forward a week -> data/report.html
python -m bot run                                        # real-time paper trading, dashboard at http://127.0.0.1:8787
python deploy/run_forever.py                             # same, auto-restarts if it crashes
```

## How it fits together

```
price feed ──► engine loop (every 60s) ──► strategy ──► risk manager ──► broker (paper / live)
                     ▲                                                        │
TradingView alert ───┘ (webhook)                         journal (SQLite) ◄───┘ ──► dashboard
```

| File | Job |
|---|---|
| `bot/engine.py` | Main loop. A failing tick is logged and the loop keeps going. |
| `bot/brokers/paper.py` | Simulated fills, slippage, fees, cash, margin for futures, multipliers for options. |
| `bot/brokers/live_stubs.py` | Webull / Coinbase placeholders. They refuse to start until built. |
| `bot/risk.py` | Order and position size limits, max positions, daily loss halt, max drawdown halt. |
| `bot/market_hours.py` | Crypto 24/7; stocks/options 9:30–16:00 ET; CME futures Sun 18:00–Fri 17:00 ET. |
| `bot/strategies/sma_cross.py` | Example strategy (moving-average cross + stop-loss). Not a proven edge. |
| `bot/webhook.py` | TradingView webhook, `/health`, live dashboard. |
| `bot/journal.py` | SQLite log; `python -m bot export --run <id>` writes CSVs. |
| `bot/signals.py` | Signal library shared by backtests and live trading (trend, breakout, momentum, RSI-2...). |
| `bot/backtest.py`, `bot/research.py` | Daily backtester and out-of-sample research. Results in `research/RESEARCH.md`. |
| `bot/strategies/target_weight.py` | Runs any signal live, once per day, sized like the backtester. |
| `bot/guards.py` | Rejects bad prints, unconfirmed spikes, frozen feeds. |
| `bot/notify.py` | Phone alerts via ntfy.sh or Discord (`NOTIFY_URL`). |
| `HANDOFF.md` | Latest checkpoint: status, findings, owner to-dos, next steps. |

## TradingView alerts

Alert message body:
```json
{"secret": "<WEBHOOK_SECRET>", "symbol": "BTC-USD", "action": "buy", "qty": 0.01}
```
`action` is `buy`, `sell` or `close`. TradingView webhooks need a paid TradingView plan and a public HTTPS URL,
so run a tunnel (Cloudflare Tunnel or ngrok) to `127.0.0.1:8787`. Don't open a port on your router.

## Running 24/7 on a laptop

- Turn off sleep while plugged in and keep it on power. A sleeping laptop misses ticks.
- Start on boot: Windows Task Scheduler ("At startup", run `python deploy/run_forever.py` in this folder),
  macOS launchd, or Linux `deploy/trading-bot.service`.
- Check `data/heartbeat.json` or `/health`. If `last_tick` is old, the bot is stuck.

## Data sources

Set `source:` per instrument in `config.yaml`: `sim` (made-up prices), `coinbase` (real crypto prices, no key),
`fmp` (real quotes, needs `FMP_API_KEY`). Options and futures are simulated only for now.

## Known gaps (next steps)

See `HANDOFF.md`: live broker adapters (Alpaca paper, then Webull), maker/limit execution,
real option chains and expiry, futures rolls.
