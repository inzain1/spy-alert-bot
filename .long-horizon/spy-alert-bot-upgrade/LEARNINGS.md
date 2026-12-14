# LEARNINGS — spy-alert-bot-upgrade
## Good (worked)
## Bad (didn't work / traps)
- [transfers] This Windows machine has no Python and no git on PATH; check toolchain at preflight before planning heavy work. Git lives in GitHub Desktop's bundle.
- [transfers] Rule-of-thumb intraday TA signals (bounces, trend, ORB, PDH/PDL, VWAP proxy) showed no edge vs a same-minute coin flip on 14 years of SPX 1m. Always score against a same-time random-direction baseline; trend-of-period drift makes one-directional signals look good.
- [transfers] Delivery delay is part of the signal: 1-min delay roughly halved the opening-drive edge; gap-and-go vanished. GitHub Actions 5-min cron is unsuitable for time-sensitive intraday alerts.
- [run-specific] HistData SPXUSD timestamps follow London time −5h (European DST), not "EST without DST" as its FAQ says.
## Good (worked) — additions
- [transfers] Pre-register the split (design/validate/holdout by date) and the final rule set before touching holdout; researchers wrote pass criteria before results.
- [transfers] Critic mutation-testing of must-fail tests (break each guard in a scratch copy) found a test-harness gap (conftest module list) that green tests hid.
## Ideas (not tried / for next run)
- Alpaca free 1m SPY with volume (2016+) to test volume/real-VWAP signals.
- Record free yfinance 0DTE chain snapshots daily to test option-chain features later.
