# Copy trading ("FOMO") as a tradebot add-on — research note (2026-12-19)

## What Fomo is

Fomo (fomo.family) is a mobile, self-custodial crypto app with a social feed: you see what
top traders buy in real time and can follow them. Reviewers disagree on whether it counts as
copy trading. The neutral reviews call it *social* trading: you see a trade and tap to copy
it, and nothing is mirrored automatically.

Facts relevant to tradebot:
- **Chains:** Solana, Base, BNB Chain, Monad and Robinhood Chain spot trading. Perpetuals
  (since June 2026) are executed on Hyperliquid and Trade[XYZ].
- **Fees:** about 0.50% on spot, per a third-party listing; not verified.
- **API:** none public, as far as I found. Fomo is an app, not a data feed.
- **What its traders buy:** mostly on-chain tokens (memecoins and new launches). Most of
  them are not on Coinbase or Alpaca, the markets tradebot trades.

So "plug Fomo into the bot" isn't possible directly. Its *idea* is, through public data.

## Where copyable trades are actually public

| Source | What you can see | Delay | Fits tradebot? |
|---|---|---|---|
| **Hyperliquid** (where Fomo's perps run) | Any address's positions and fills via its public info API; a public leaderboard of top accounts | Seconds | **Best fit.** Its big coins (BTC, ETH, SOL, HYPE, XRP, DOGE…) are on Coinbase too |
| On-chain wallets (Solana/Base) | Every swap a wallet makes | Seconds | Weak: mostly tokens tradebot can't trade; would need DEX prices to paper-trade |
| Polymarket wallets | Positions of top bettors | Seconds | No: prediction markets, not tradebot's markets |
| US Congress disclosures / 13F filings | Stock buys by politicians and funds | 30–45 days (13F: a quarter) | Not for day trading; maybe for Setup D-style swing ideas |

## Caveats from the research

- Most open-source copy bots on GitHub have few stars. Their safety and upkeep are unknown,
  so read the code before trusting one.
- A trader near the top of a leaderboard is often there by luck or leverage. Many people who
  copy top wallets blindly still lose money.
- Copying adds lag: you enter after the leader, at a worse price. Their size, leverage and
  shorts don't translate to a long-only, fixed-risk bot.

## How it fits tradebot (built 2026-12-20: `tradebot/copytrade.py`, setup K)

1. **Source:** a `copy` signal module that polls the Hyperliquid info API for a list of
   followed addresses (`COPY_ADDRESSES` in `.env`). You choose them, for example from the
   leaderboard.
2. **Filter:** act only on a *new long* in a coin tradebot can trade (in the Coinbase
   universe). Ignore shorts, leverage and size.
3. **Signal:** setup `K: copy <address>`. Entry is the current Coinbase price, the stop uses
   the bot's own rule (ATR or 2%), and the target is 2R or the J ceiling. Optionally exit
   when the leader closes their position.
4. **Same gate:** every copy goes through the risk manager, the paper broker and the
   journal like any other setup. That gives each followed trader their own row in
   `journal stats`, so after 20+ trades you can tell who is worth copying.
5. **Paper only**, like everything else in v0.1.

As built: `COPY_ADDRESSES=auto` follows the leaderboard's top 10 accounts by all-time profit
that are also up this month and this week, hold at least $250k, and turn over 0.5x-30x their
account a month (no market makers); the list refreshes daily. Positions held at startup are
never copied, only longs opened afterwards, and only if they are at least 1% of the leader's
account. Stop: 1.5x the 1-hour ATR, kept between 1% and 4%; target 2R, widened to 2R after
fees in explore; 72-hour time stop; the copy closes when the leader closes or flips short.
Copies land in the `coinbase` paper account, so the crypto autopilot manages their stops and
targets and the daily loss limits apply. Tests: `tests/test_copytrade.py`.

## Sources

- https://www.datawallet.com/crypto/fomo-app-explained
- https://polymart.app/crypto/fomo
- https://cryptobriefing.com/fomo-app-surpasses-cash-app-iphone-rankings/
- https://en.wikipedia.org/wiki/Fomo_(platform)
- https://github.com/CodeX2124/Polymarket-Copy-Trading-bot
- https://www.coingecko.com/learn/build-high-frequency-crypto-copy-trading-bot
- https://hackernoon.com/i-built-a-claude-code-toolkit-that-checks-copy-traders-before-you-copy-them
