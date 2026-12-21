# Manual trading guide (use with `tradebot scout`)

This is the hand-trading companion to the bot. The bot paper-trades on its own; this guide is
for the trades **you** place in Webull or Coinbase, using the market scout to find what is moving.
It uses the same rules as the bot (Rulebook v0.1), so your trades and the bot's can be compared
in one journal.

Not financial advice. Most new day traders lose money. The goal for now is a clean process and
honest records, not profit.

---

## 1. Words you will see

| Word | Meaning |
|---|---|
| **Ticker (symbol)** | The short code for a stock or coin: AAPL = Apple, NVDA = Nvidia, BTC-USD = Bitcoin in dollars |
| **In play** | A stock moving much more than usual today, usually because of news |
| **Catalyst** | The reason it moves: earnings, FDA decision, contract, upgrade/downgrade, lawsuit, macro data |
| **Gap** | Today's open is far from yesterday's close (gap up / gap down) |
| **Relative volume (RVOL)** | Volume compared with normal. The scout shows "volume 3.2x normal pace": three times as much as yesterday by this time of day |
| **R** | Your risk on one trade (entry minus stop, times shares). A 2R winner makes twice what you risked |
| **Futures** | Contracts on an index or commodity (ES = S&P 500, NQ = Nasdaq 100, CL = oil, GC = gold). Here they are **context only**: they tell you the mood of the whole market |

## 2. Run the scout

```bash
tradebot scout                 # one scan: stocks, crypto, futures, smart money
tradebot scout stocks --top 20
tradebot scout --watch 5       # every 5 minutes; phone alert when a new name enters the top 5
```

To keep it running with the bot, add `TRADEBOT_SCOUT=5` to `.env`; the supervisor starts it and
the page is at **http://<bot PC>:8787/scout** (works on your phone on home Wi-Fi). Every scan also
writes `scout_tradingview.txt`: in TradingView, open the watchlist panel, then the watchlist menu
> **Import list**, and pick that file. You get the day's movers with their charts in one click.

What each part tells you:

- **Market context:** if ES and NQ are both down more than 1%, longs fight the tide. Be pickier.
  A VIX jump means wider swings: size smaller.
- **Stocks in play:** ranked by size of move + volume pace + gap + news. The "why" column says
  exactly what scored. "No headline found" on a big mover is a warning, not a buy signal.
- **Crypto movers:** 24 h change and volume on Coinbase, thin coins (< $5M a day) left out.
- **Smart money:** what Hyperliquid's most consistent winners hold right now. "4 long / 0 short"
  on SOL means agreement among people who have made money for months. It is a reason to *look*,
  never a reason to buy on its own.

## 3. Daily routine (stocks, times are Eastern)

| Time | Do |
|---|---|
| 8:30–9:15 | Run `tradebot scout`. Read market context. From "stocks in play" pick **at most 3** names with a real catalyst and volume. Mark yesterday's high/low and pre-market high/low on each chart |
| 9:30–9:45 | **Watch only.** The first 15 minutes are the noisiest. The bot doesn't trade before 9:45 either |
| 9:45–11:30 | Main window. Take setups from section 5 only, max **4 trades** a day |
| 11:30–14:00 | Midday is slow and choppy. Manage open trades; new entries only on an A+ setup |
| 14:00–15:30 | Second window. Last new entry 15:30 |
| 15:55 | Flat. No day trade is held overnight |
| After close | Log every trade (section 7), 5 minutes |

Crypto trades 24/7, so pick your own two windows and keep them. US morning (9:30–11:30 ET) is when
crypto volume is highest.

## 4. Is this mover tradeable? (60-second check)

Skip it if any answer is "no".

1. **Catalyst:** can I say in one sentence why it moves? (Scout headline, or Webull's news tab.)
2. **Volume:** at least 2x normal pace, and more than ~1M shares traded today?
3. **Price:** between $10 and $300 (Rulebook)? Under $5 is penny-stock territory: spreads and halts.
4. **Spread:** bid-ask spread under ~0.1% of the price? Wide spreads eat the edge.
5. **Room:** is there 2R of space to the next obvious level (yesterday's high, round number)?
6. **Market:** is the market context not fighting me?

## 5. The three allowed setups (same as the bot)

Write the plan **before** you click buy: entry, stop, target, shares.

**A. Opening range breakout (stocks).** Mark the high and low of the first 15 minutes (9:30–9:45).
Enter when a 5-minute candle closes above the high on rising volume. Stop just under the range
midpoint or the low. Target 2R. Exit by 11:30 if it hasn't worked.

**B. VWAP pullback (stocks and crypto).** In a stock that is up and holding above VWAP (the
volume-weighted average line on Webull/TradingView), wait for a pull back to VWAP that holds, then
a green candle bouncing off it. Stop under the pullback low. Target 2R or the day's high.

**C. Range support bounce (crypto).** In a coin that has bounced between the same floor and
ceiling for hours, buy near the floor after a green candle, stop under the floor, target the
ceiling (must be ≥ 2R after fees).

Fees matter on Coinbase: at 0.5% per side a 1% move is mostly fees. Use limit orders and wider
setups (C) for crypto.

## 6. Risk rules (non-negotiable)

| Rule | Number |
|---|---|
| Risk per trade | 0.5% of the account. Shares = (account × 0.005) ÷ (entry − stop) |
| Max position | 25% of the account (stocks), 20% (crypto) |
| Trades per day | 4 |
| Stop after | 3 losing trades, or −1.5% on the day. Done until tomorrow |
| Two losses in a row | 15-minute break, away from the screen |
| Stops | Set when you enter. Move them up, never down |
| Week | −4% on the week: stop until Monday |

Example: $10,000 account, entry $50.00, stop $49.50. Risk $50 ÷ $0.50 = 100 shares ($5,000,
under the 25% cap). Target 2R = $51.00.

## 7. Log every trade

```bash
tradebot journal add --asset stock --symbol NVDA --setup "B: VWAP pullback" \
  --entry 140 --stop 139.3 --exit 141.4 --qty 20 --note "scout #2, earnings beat"
```

Add `--mistake chased` (or `"early entry"`, `"no stop"`, `"moved stop"`, `oversized`,
`"off-plan symbol"`, `"revenge trade"`, `"held past time stop"`) and `--broke-rules` when true. `tradebot journal stats`
then compares your trades, the bot's and the autopilot's per setup. After 20 trades per setup
you will know which ones work **for you**.

## 8. Copy trading: what actually exists (checked Dec 2026)

| Platform | Can you copy other traders? |
|---|---|
| **TradingView** | No copy trading. You can follow people's published ideas and scripts; treat them as opinions |
| **Webull** | No copy or social trading ([BrokerChooser, updated Dec 15 2026](https://brokerchooser.com/invest-long-term/learn/social-trading-at-webull)) |
| **Coinbase** | No copy trading for US users |
| **Fomo** | Social crypto app: see top traders' buys and tap to copy. Mostly on-chain memecoins, not Coinbase coins. No public data feed |
| **Robinhood Social** | Beta since March 2026: follow verified traders, copy **by hand** only, no auto-mirroring ([Fortune](https://fortune.com/2026/03/18/robinhood-rolls-out-long-awaited-social-feature-to-let-users-track-and-copy-other-traders/)) |
| **Hyperliquid** | Every account's positions are public. The bot copies the top ones on paper (setup K) and the scout's "smart money" table shows what they hold |

How to use it by hand: when smart money leans hard one way on a coin that is also on the scout's
movers list, run the section 4 check and wait for a section 5 setup. Copying blind means entering
late, at a worse price, without knowing the leader's stop or leverage. The bot's setup K journal
rows show, per leader, whether copying them would have paid: check `tradebot journal stats`
before trusting any one trader.

## 9. Futures, later

The project plan is stocks and crypto first, futures once the process is stable. Futures use
leverage: one ES contract moves $50 per index point, so a normal 20-point day is $1,000 per
contract. Until then, read them as the market's mood (section 2), and practise with micro
contracts (MES, MNQ: 1/10 the size) on paper only.
