# SPY Alert Bot

A small, free-to-run bot that watches SPY intraday price action, detects
support/resistance zones and a handful of rule-based entry signals, and
pushes an alert to Discord when one fires. Built to support your own
manual trading decisions -- it does not place trades, and it does not
use options-specific data (see "Upgrading the data feed" below).

## What it actually does

Every cycle (default: every 5 minutes during market hours) it:

1. Pulls the last few days of 5-minute SPY bars from Yahoo Finance (free, via `yfinance`).
2. Computes VWAP, EMA9/EMA20, RSI(14), and ATR(14).
3. Builds support/resistance **zones** from swing highs/lows, the prior day's high/low/close, and today's opening-range high/low -- nearby levels get merged so you don't get five alerts for one area.
4. Checks the latest bar against three signal types:
   - **Bounce** -- price tested a zone and reversed, confirmed by RSI turning and above-average volume.
   - **Breakout** -- price closed decisively through a zone with volume.
   - **Trend** -- price/EMA9/EMA20/VWAP are stacked in one direction with RSI confirming (works even without a nearby zone).
5. Sends any new signal to Discord as an embed showing the price, the zone, and exactly which conditions fired -- and logs it to `alerts_log.csv`.
6. Applies a cooldown (default 20 min) per zone+direction so it doesn't spam you every 5 minutes while price sits at the same level.

Every alert tells you *why* it fired. If you don't understand or don't trust a rule, change it -- the logic is short and in plain Python (`signals.py`), not a black box.

## Setup

### 1. Create a Discord webhook
In your Discord server: Server Settings -> Integrations -> Webhooks -> New Webhook. Pick the channel you want alerts in, copy the **Webhook URL**.

### 2. Put this in a GitHub repo
```
git init
git add .
git commit -m "SPY alert bot"
git remote add origin <your-repo-url>
git push -u origin main
```

### 3. Add the webhook as a repo secret
Repo -> Settings -> Secrets and variables -> Actions -> New repository secret:
- Name: `DISCORD_WEBHOOK_URL`
- Value: the URL from step 1

### 4. That's it
`.github/workflows/spy_bot.yml` runs automatically every 5 minutes during market hours, for free, on GitHub's infrastructure -- no server for you to run or pay for. You can also trigger a run manually from the repo's Actions tab (`workflow_dispatch`).

### Running locally (optional, for testing)
```
pip install -r requirements.txt
export DISCORD_WEBHOOK_URL="https://discord.com/api/webhooks/..."
python main.py --force-off-hours   # bypasses the market-hours check for testing
```

## Tuning the signals

Everything is a knob in `config.py` (or an env var of the same name), e.g.:

- `SWING_STRENGTH` -- higher = fewer, more significant support/resistance levels.
- `VOLUME_CONFIRM_MULT` -- how much above-average volume is required to confirm a signal. Lower it if you're getting too few alerts, raise it if you're getting too many low-quality ones.
- `COOLDOWN_MINUTES` -- how long before the same zone can alert again.
- `INTERVAL` -- bar size. 5m is a reasonable default; 1m is noisier but yfinance only keeps ~7 days of 1m history vs ~60 days of 5m.

Start by running it for a week against your own judgment: does a "bullish bounce" alert actually line up with places you'd have taken the trade yourself? Adjust the thresholds from there rather than trusting the defaults blindly.

## Important limitations -- read this

- **This is not financial advice, and it is not a signal service you should trade blindly off of.** It's a rules-based assistant meant to reduce the "trading blind" feeling by surfacing levels and reactions you might otherwise miss -- you still need to evaluate each alert yourself before acting.
- **No options data.** SPY's underlying price is free; live option chains, Greeks, implied volatility, and open interest are not. Alerts give you a directional bias (calls vs. puts) but do *not* pick a strike or expiry -- you need to check the actual option chain (spread width, IV, OI) before entering anything. See below for how to add this.
- **yfinance is unofficial.** It scrapes Yahoo Finance rather than using a supported API, so it can occasionally break or rate-limit. `main.py` treats a failed fetch as "skip this cycle," not a crash, but don't rely on 100% uptime.
- **No backtest yet.** These rules haven't been validated against historical outcomes -- treat v1 as a way to *see* signals and build a track record (the CSV log), not as a proven strategy. That's a natural next step once you've watched it for a while.
- **Market holidays aren't handled.** The bot will just find no new bars and skip the cycle on a holiday, which is harmless but not "smart."

## Upgrading the data feed (when you're ready to go beyond price action)

To get real options-specific signals (IV rank/percentile, unusual options volume, Greeks-based entries, 0DTE-specific setups) you'll need a paid market data provider, since none of that is available for free with any real reliability. Reasonable options as of 2026, roughly cheapest to most complete:
- **Tradier** -- brokerage + market data API, has a developer/sandbox tier.
- **Polygon.io** -- options data add-on, real-time chains/Greeks on paid tiers.
- **ThetaData** -- historical + real-time options data, built specifically for options (Greeks, IV surfaces).
- **Alpaca** -- free real-time-ish equities data bundled with a brokerage account; options data is more limited.

Because `data.py` is the only place that talks to Yahoo Finance, swapping providers means rewriting `fetch_bars()` to call the new API and return the same `[Open, High, Low, Close, Volume]` DataFrame shape -- the indicator, signal, and alert code don't need to change.

## Natural next steps (deliberately not in v1)

- **Results tracking**: score each alert against what price did afterward (e.g., did it move N points in the signaled direction within X bars?) and post a running win-rate to Discord weekly. `alerts_log.csv` already has everything needed to build this.
- **Multi-symbol**: loop `SYMBOL` over a watchlist instead of hardcoding SPY.
- **Dashboard**: a small web app (e.g. built in Lovable, reading `alerts_log.csv`/a database) showing alert history, charts with the zones drawn on, and running accuracy stats -- more useful once there's real history to look at.
- **Backtesting**: replay the same `indicators.py`/`signals.py` logic over historical data to see how the rules would have performed before trusting them live.
