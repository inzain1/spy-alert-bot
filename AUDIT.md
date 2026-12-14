# SPY Alert Bot audit (15 December 2026)

**Bottom line.** The bot is fast and the live code matches its backtest exactly. It works well as a
personal "something is happening in SPY" alarm. It is not yet proven to predict direction: over
2,055 backtested alerts it was right 51.7% of the time, and the honest range (95%) is 49.8% to 53.5%,
which still includes a coin flip. Two things block selling it as a product: the data licence and
where it runs. A paid data plan would not make it more accurate.

## Top 5 recommendations

| # | What | Why (evidence) | Effort |
|---|---|---|---|
| 1 | **Before sharing or selling: sort out data rights and hosting.** Keep it personal until then. | Alpaca's support page says its API data cannot be redistributed; the public dashboard and Discord alerts are built from that data. GitHub's terms say Actions runners may not be used for activity unrelated to building, testing or publishing the repo's software, which a live alert service arguably is. | Decision now. Hosting on a small server about $5 to $10 a month; a data licence would need a provider that allows redistribution (cost unknown, ask Alpaca). |
| 2 | **Check real speed on the first live day.** Log how many seconds each alert takes from bar close to Discord. | Alpaca builds each 1-minute bar about 1 second after the minute. One forum user saw recent bars 5 to 15 minutes late from the endpoint the bot uses (probably because they asked for full-market data, which the free plan delays 15 minutes; the bot asks for IEX). Not yet seen live. If bars arrive late, the bot's 3-bar staleness guard silently drops alerts. | Small: one log line, read the Actions log after the open. |
| 3 | **Recompute each trigger's track record on IEX bars** (what the live bot actually sees). | IEX carries only 3.6% of SPY's volume. Price triggers match the full market 85 to 96% of the time, but volume triggers do not: "Volume surge" 55%, "Exhaustion at the low" 17%, "Exhaustion at the high" 46%. So the percentages shown in those alerts come from data the bot never sees. IEX history is free. | Small. |
| 4 | **Fewer, clearer alerts: drop the weakest triggers** once 4 weeks of live score agree. | Below 50% in both years: "Reclaimed VWAP" (45%, 42%), "Lost VWAP" (46%, 38%), "Broke above yesterday's high" (42%, 49%). Steadiest: "Opening range breakout" (55%, 54%) and "Volume surge" (53%, 53%). | Small (config). Decide on live data, not on the backtest alone. |
| 5 | **Health check you can see.** Show "last check at hh:mm" on the page and post one Discord warning if the bot stops. | The bot restarts itself every ~5h40m (hand-over gap measured at about 20 seconds). But if a run fails, the only restart is GitHub's own timer, which fired about once a day on this repo, at random hours (06:47 and 06:30 UTC on 10 and 11 Dec, 07:43 on Saturday 12 Dec, 14:02 on 14 Dec). A silent stop is the most likely failure. | Small to medium. |

## 1. Basics: does it run reliably, and how fast?

- **Every trading minute:** yes, by design. One check 8 seconds after each 1-minute bar, 9:31 to the close; holidays and half days come from a built-in NYSE calendar; 1-minute grid gaps are filled; each alert is recorded before it is posted, so a normal hand-over never repeats one (if a run crashes outright, its state since the run started is lost, and an alert from the last 3 minutes could be posted again). Live replay of 23 real days through the live code: 89 of 89 alerts identical to the backtest, one summary per day.
- **Hand-over between runs:** about 20 seconds (last check 19:40:10, next run's first check 19:40:31 on 14 Dec), so at most one check falls in the gap.
- **Weak spots:** (a) a failed run does not start the next one, so recovery depends on GitHub's unreliable timer (see #5); (b) if the 16:00 check falls in a gap, that day's summary is skipped; (c) if the 9:30 IEX bar is missing, the opening range starts one minute late (small effect).
- **Speed:** Discord gets the alert about **10 to 15 seconds** after the bar closes (check at +8 s, one data request, one post). The page shows it about **45 to 70 seconds** later (push a few seconds, GitHub Pages publish 35 to 43 seconds measured on five builds, page refresh every 20 s). The TradingView chart on the page is 15 minutes delayed (free widget).
- Not yet observed on a live session: the new real-time code starts on 15 Dec. Confirm with recommendation #2.

## 2. Accuracy: is the backtest honest?

- **No look-ahead:** triggers use only bars up to the alert bar; scoring starts at the next bar's open. **Same code as live:** `rt_signals.py` is shared, and the live replay matched it exactly.
- **Enough data?** 479 sessions, 2,055 alerts. Enough to say "not worse than a coin flip", not enough to prove an edge (95% range 49.8% to 53.5%). Per-trigger numbers (38 to 431 alerts each) are rough.
- **Not fully clean:** 2026 was the untouched test year, but it was looked at again for later changes (looser settings, the exhaustion trigger). From now on the live score is the honest test.
- **Half days** are left out of the backtest but traded live (minor).
- **Option reality:** buying an at-the-money option on every alert lost on average in a rough estimate (same-day option held 30 min: about -$6 per contract on a ~$270 premium, 39% of trades profitable; next-day option: about -$3). The bot is an attention alarm, not a buy signal.
- **IEX vs full market (71 sessions, Sep to Dec 2026):** prices nearly identical (typical close difference 0.26 basis points, 95% under 1.6 bp). IEX fires slightly more alerts (5.0 vs 4.5 a day); 74% of full-market alerts also fire on IEX. Hit rate on the same scoring: IEX 53.2%, full market 51.3%, within noise. **IEX is not less accurate.**

## 3. Compared with tools traders already use

| Tool | Alerts on | Speed | Shows results? | Price |
|---|---|---|---|---|
| TradingView | Any price, indicator or drawing condition you set; webhooks on paid plans | Real-time with a data subscription | No track record of your alerts | Free (few alerts) to about $200/month |
| Trade Ideas | 500+ built-in alert types across all stocks; Holly AI signals with entry, stop and target | Streaming, every trade | Backtests (OddsMaker), AI stats | About $89 to $178/month |
| thinkorswim | Price, study and custom-script conditions; push to phone | Real-time | No | Free with a Schwab account |
| Benzinga Pro | News, audio squawk, price/volume "Signals" | Real-time (Essential plan) | No | About $147 to $197/month |
| Unusual Whales | Unusual options trades (flow), custom flow alerts | Real-time (paid), free tier delayed | No | From about $50/month |

**What we have that most don't:** a published live score for every alert, and a plain "setup fails if" level on each one.
**What we're missing that matters most for 0DTE momentum:** (1) the actual option premium at the moment of the alert; (2) options-flow or market-breadth context (big SPY option orders, NYSE TICK), which is what Unusual Whales and Benzinga sell; (3) a reliable, always-on host.

## 4. Improvements that stay free (ranked, after the top 5)

1. **Approximate option price in each alert** from Alpaca's free "indicative" options feed (to verify it works on the free plan). Helps 0DTE decisions directly. Medium effort.
2. **Stream instead of poll** (Alpaca's free IEX websocket): alerts within a second or two of a trigger instead of 10 to 15 s. Only worth it after moving off GitHub Actions. Medium effort.
3. **Time-of-day filter:** check from live data whether the first and last 30 minutes behave differently, and label or skip weak windows. Small effort.
4. **Weekly score in Discord** (one message on Fridays) next to the daily summary. Small effort.

## What a paid data plan (Alpaca Algo Trader Plus, $99/month) would actually change

- **Would improve:** volume-based triggers would see the same volume as the backtest (today 17 to 55% overlap); real-time options data (OPRA) would allow exact option prices in alerts.
- **Would not improve:** price triggers (already 85 to 96% the same, prices within a fraction of a basis point) or overall accuracy (IEX 53.2% vs full market 51.3% on the same 71 days).
- **When it is worth it:** only if the live score stays at or above about 52% over 4 to 6 weeks and you want exact option prices. Buying it for accuracy alone is not supported by the evidence.

## Sources and how this was checked

- Live-vs-backtest replay, confidence range and option estimate: `rt_research.py` on Alpaca SPY 1-minute bars 2025-01 to 2026-11 (479 sessions).
- IEX vs full market: `audit/iex_vs_sip.py`, run read-only on GitHub Actions (audit branch), 1 Sep to 12 Dec 2026.
- Hand-over gap and Pages timing: GitHub Actions run logs of 14 Dec 2026.
- Alpaca bar timing: https://alpaca.markets/learn/stock-minute-bars ; forum report of delayed REST bars: https://forum.alpaca.markets/t/morning-9-30-am-to-9-40-missing-data-points/18468
- Alpaca redistribution: https://alpaca.markets/support/redistribute-alpaca-api
- GitHub Actions terms: https://docs.github.com/en/site-policy/github-terms/github-terms-for-additional-products-and-features
- Competitors: tradingview.com/pricing, trade-ideas.com/pricing, schwab.com (thinkorswim alerts), benzinga.com/pro/pricing, unusualwhales.com/pricing (checked 15 Dec 2026).

This audit is information for your own decisions, not financial or legal advice.
