"""
Configuration for the SPY alert bot.

All values can be overridden with environment variables of the same name
(useful for GitHub Actions secrets / local .env files). Nothing here
requires a paid data or brokerage subscription -- price data comes from
Yahoo Finance via yfinance.
"""
import os

# --- Alerting -----------------------------------------------------------
DISCORD_WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK_URL", "")

# --- Market ---------------------------------------------------------------
SYMBOL = os.environ.get("SYMBOL", "SPY")

# Bar interval used for signal detection. yfinance supports 1m/2m/5m/15m/etc.
# 5m is a good default: enough resolution for intraday zones, low noise,
# and yfinance keeps ~60 days of 5m history (only ~7 days of 1m history).
INTERVAL = os.environ.get("INTERVAL", "5m")

# How many days of history to pull each run. Needs to cover the lookback
# windows used for swing-based support/resistance (see indicators.py).
LOOKBACK_PERIOD = os.environ.get("LOOKBACK_PERIOD", "5d")

# --- Indicators -------------------------------------------------------
EMA_FAST = int(os.environ.get("EMA_FAST", 9))
EMA_SLOW = int(os.environ.get("EMA_SLOW", 20))
RSI_LEN = int(os.environ.get("RSI_LEN", 14))
ATR_LEN = int(os.environ.get("ATR_LEN", 14))

# Number of bars on each side a bar must beat to count as a swing high/low
# (a "fractal"). Higher = fewer, more significant levels.
SWING_STRENGTH = int(os.environ.get("SWING_STRENGTH", 3))

# Nearby swing levels within this many ATRs of each other get merged into
# a single zone.
ZONE_MERGE_ATR_MULT = float(os.environ.get("ZONE_MERGE_ATR_MULT", 0.35))

# How close price needs to be to a zone (in ATRs) to count as "testing" it.
ZONE_TOUCH_ATR_MULT = float(os.environ.get("ZONE_TOUCH_ATR_MULT", 0.25))

# How far beyond a zone price must close (in ATRs) to count as a breakout.
BREAKOUT_ATR_MULT = float(os.environ.get("BREAKOUT_ATR_MULT", 0.15))

# Volume must be at least this multiple of the recent average to confirm
# a bounce/rejection/breakout signal (a hard requirement for those three
# kinds). Trend signals do NOT require this outright -- see the trend
# block in signals.py -- volume below this line just drags that alert's
# conviction score down instead of blocking it.
VOLUME_CONFIRM_MULT = float(os.environ.get("VOLUME_CONFIRM_MULT", 1.3))

# --- Data freshness -----------------------------------------------------
# Never alert on a bar that closed more than this many minutes before the
# run (a frozen / lagging feed, or a holiday where Yahoo returns the previous
# session). A healthy fetch always has a bar that closed < 1 interval ago.
MAX_BAR_AGE_MINUTES = float(os.environ.get("MAX_BAR_AGE_MINUTES", 10))

# --- Signal hygiene -----------------------------------------------------
# Don't re-fire the same zone+direction alert within this many minutes.
COOLDOWN_MINUTES = int(os.environ.get("COOLDOWN_MINUTES", 20))

# --- Logging --------------------------------------------------------------
LOG_FILE = os.environ.get("LOG_FILE", "alerts_log.csv")
STATE_FILE = os.environ.get("STATE_FILE", "state.json")

# --- Higher-timeframe trend filter -----------------------------------------
# Only let a signal through if its direction agrees with the trend on a
# slower timeframe, built by resampling the same bars already fetched (no
# extra network call, and automatically walk-forward safe in backtest.py
# since it only ever sees bars up to "now"). Meant to cut down on signals
# that fire during choppy, directionless stretches on the base interval.
# A "neutral" higher-timeframe reading (no clean EMA stack, or not enough
# higher-timeframe bars accumulated yet) doesn't filter anything -- there's
# nothing confident to disagree with. Set HTF_FILTER_ENABLED=false to fall
# back to the original single-timeframe rules. See indicators.htf_trend.
# An EMPTY value means the default (on): the scheduled backtest workflow passes
# `${{ inputs.htf_filter }}`, which is empty on schedule, and that used to switch
# the filter OFF for every weekly backtest whose stats feed the live alerts.
HTF_FILTER_ENABLED = (os.environ.get("HTF_FILTER_ENABLED") or "true").strip().lower() == "true"
HTF_RESAMPLE_MINUTES = int(os.environ.get("HTF_RESAMPLE_MINUTES", 15))
HTF_EMA_FAST = int(os.environ.get("HTF_EMA_FAST", 9))
HTF_EMA_SLOW = int(os.environ.get("HTF_EMA_SLOW", 20))

# Which signal kinds the filter actually applies to. Trend-following
# signals only, by default -- a bounce is specifically meant to catch a
# reversal AT a zone, which by definition happens before the slower
# timeframe has flipped, so gating bounces on HTF agreement would filter
# out exactly the early reversals they're designed to catch (this was
# confirmed empirically: a blanket version of this filter ate the
# project's own synthetic support-bounce test case). Breakout is left out
# by default too, since a breakout against the prevailing HTF trend can
# be a genuine early trend change rather than noise -- add "breakout" here
# if you want to experiment with gating it as well.
HTF_FILTER_KINDS = {k.strip() for k in os.environ.get("HTF_FILTER_KINDS", "trend").split(",") if k.strip()}

# --- Quality filter -------------------------------------------------------
# Combines the backtested win rate for this exact signal type with the
# alert's own conviction score into a single PASS/FAIL/UNDECIDED verdict
# (see alerts.filter_verdict). These are reasonable starting points, not
# validated thresholds -- 55% gives some margin above the 50% breakeven
# line (to cover spread/theta costs a 1:1 ATR backtest doesn't model), and
# 6/10 conviction requires more than a bare-minimum qualifying setup.
# Tune both as you accumulate live results in live_results_log.csv.
FILTER_MIN_WIN_RATE = float(os.environ.get("FILTER_MIN_WIN_RATE", 55.0))
FILTER_MIN_CONVICTION = int(os.environ.get("FILTER_MIN_CONVICTION", 6))
