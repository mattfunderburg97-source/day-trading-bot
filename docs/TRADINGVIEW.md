# TradingView set-up for tradebot (paper)

TradingView does two jobs here:

1. **Charts.** The dashboard's **Charts** tab (key `7`) embeds TradingView's free live chart for any coin or
   stock. Nothing to configure.
2. **Signals.** A TradingView alert can send a trade idea to the bot. It goes through the same risk checks
   as the bot's own setups and becomes a **paper** trade. TradingView never gets broker keys.

TradingView has no data API for bots, so the bot cannot read your TradingView charts or indicators. It
gets its own real-time prices: Coinbase public candles for crypto (refreshed every minute) and Alpaca's
real-time IEX feed for stocks. Alerts are the only way TradingView talks to the bot.

## 1. Account settings

| Setting | Where | Value |
|---|---|---|
| Plan | Subscription | **Essential or higher**. The free plan can't send webhooks. |
| Two-factor sign-in | Profile → Settings → Security | **On**. TradingView requires it for webhooks. |
| Time zone | Chart → bottom-right clock | **(UTC-5) New York**, so times match the bot and the dashboard. |
| Chart type | Chart toolbar | Candles |
| Session | Chart settings → Symbol → Session | Regular trading hours for stocks (the bot only enters 09:35–15:45 ET). |

## 2. Watchlist: use the same markets the bot trades

Crypto: use the **Coinbase** listings, because the bot's crypto prices and simulated fills come from Coinbase:

`COINBASE:BTCUSD`, `COINBASE:ETHUSD`, `COINBASE:SOLUSD`, `COINBASE:XRPUSD`, `COINBASE:ZECUSD`,
`COINBASE:HYPEUSD`, `COINBASE:NEARUSD`, `COINBASE:VVVUSD`, `COINBASE:TAOUSD`, `COINBASE:DOGEUSD`

Stocks: `AMEX:SPY`, `NASDAQ:QQQ`, `NASDAQ:AAPL`, `NASDAQ:NVDA`, `NASDAQ:TSLA`.

A Binance or Bybit chart (`BTCUSDT`) also works: the bot converts it to `BTC-USD`. But the prices differ a
little from Coinbase's, so the bot's entry check may disagree with the chart.

Suggested indicators, matching what the bot uses: EMA 20, EMA 50, VWAP, RSI 14, ATR 14.

## 3. The alert

| Field | Value |
|---|---|
| Condition | Your indicator or strategy (see 4a / 4b) |
| Trigger | **Once per bar close**, so a half-formed candle can't fire it |
| Expiration | **Open-ended**, or it silently stops after a few weeks |
| Notifications → Webhook URL | The address in Discord / `C:\tradebot-data\tunnel_url.txt`, ending in `/webhook` |
| Alert name | Anything. Not used by the bot. |
| Message | See 4a or 4b |

**The address changes whenever the PC or the bot restarts** (free Cloudflare quick tunnel). The new one
is posted to Discord. Edit each alert and paste it in. A fixed address needs a domain on Cloudflare
(about $10/yr). Ask Claude to switch to a named tunnel when you want that.

## 4a. Simple alerts (any indicator): a fixed message

Use when you set the stop and target yourself. Replace `YOUR_WEBHOOK_SECRET` with the value of
`WEBHOOK_SECRET` in `.env` (type it yourself; never paste it into a chat), and set your own prices:

```json
{"secret": "YOUR_WEBHOOK_SECRET", "id": "{{timenow}}-{{ticker}}", "symbol": "{{exchange}}:{{ticker}}",
 "setup": "TV: my breakout", "entry": {{close}}, "stop": 45000, "target": 46600}
```

`{{close}}`, `{{ticker}}`, `{{exchange}}` and `{{timenow}}` are filled in by TradingView. A fixed stop only
makes sense for one-off alerts. For repeating signals use 4b, where the script works out the stop and
target each time.

## 4b. Strategy alerts (Pine Script): the script sends its own entry, stop and target

1. Pine Editor → New → Strategy, paste the script below, Save, Add to chart.
2. Check the Strategy Tester. Fees are already set to 0.25% a side, like the bot's Coinbase setting.
3. Create an alert on the strategy. Set **Message** to exactly this (with your secret):

```json
{"secret": "YOUR_WEBHOOK_SECRET", "order": {{strategy.order.alert_message}}}
```

The secret stays in the alert, never in the script, so the script is safe to share. Entry alerts become
paper trades. Exit alerts are answered "ignored", because the bot manages its own exits with the stop,
the target, a time stop and the kill switch.

```pine
//@version=6
strategy("tradebot EMA cross + ATR stop (long only)", overlay = true, initial_capital = 3000,
     default_qty_type = strategy.percent_of_equity, default_qty_value = 10,
     commission_type = strategy.commission.percent, commission_value = 0.25, slippage = 2)

fastLen = input.int(20, "Fast EMA")
slowLen = input.int(50, "Slow EMA")
atrMult = input.float(1.5, "Stop = ATR(14) x")
rr      = input.float(2.5, "Target in R (crypto needs > 2R after fees)")

fast = ta.ema(close, fastLen)
slow = ta.ema(close, slowLen)
atr  = ta.atr(14)
plot(fast, "Fast EMA", color.teal)
plot(slow, "Slow EMA", color.orange)

var float stopPx = na
var float targetPx = na

if ta.crossover(fast, slow) and strategy.position_size == 0 and barstate.isconfirmed
    stopPx := close - atrMult * atr
    targetPx := close + rr * (close - stopPx)
    msg = '{"id":"' + str.tostring(time) + '-' + syminfo.ticker + '","symbol":"' + syminfo.tickerid +
          '","setup":"ema ' + str.tostring(fastLen) + '/' + str.tostring(slowLen) +
          '","entry":' + str.tostring(close, format.mintick) + ',"stop":' + str.tostring(stopPx, format.mintick) +
          ',"target":' + str.tostring(targetPx, format.mintick) + '}'
    strategy.entry("Long", strategy.long, alert_message = msg)

if strategy.position_size > 0
    strategy.exit("Exit", "Long", stop = stopPx, limit = targetPx, alert_message = '{"side":"sell"}')
    if ta.crossunder(fast, slow)
        strategy.close("Long", alert_message = '{"side":"sell"}')
```

## 5. What the bot does with an alert

- Long only. A `"side": "sell"` alert is ignored. A short is refused.
- **Crypto needs 2R after fees.** With a 0.25% fee a side, a 2R target before fees is not enough, and the
  bot does not move a TradingView target. Use `rr` of 2.5 or more on crypto.
- Stocks: entries only 09:35–15:45 ET on market days.
- Daily limits, pause and the kill switch apply. A duplicate `id` is ignored (TradingView retries).
- Crypto alerts land in the `coinbase` simulated account; stock alerts go to **Alpaca paper**.
- Every alert, approved or blocked, is in the dashboard's Log tab and in Discord.

## 6. Before you trust a strategy

- **Optimization flatters.** Trying 80 or 500 settings and keeping the best one finds the setting that fit
  the past, not the future. Prefer settings that work across a range, for example EMA 15–25 / 40–60, over
  one sharp peak. Check it on a second coin and a second time period.
- **Forward test.** Run it on paper for weeks. Compare the live win rate and average R with the backtest
  (`tradebot journal stats` per setup) before you believe it.
- **Diversify.** Several modest strategies on different markets beat one "perfect" backtest.
