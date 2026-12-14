"""
Configuration for the SPY alert bot (v2: opening drive + opening-drive failure).

Every value can be overridden with an environment variable of the same name.
Nothing here needs a paid data or brokerage subscription: prices come from
Yahoo Finance via yfinance.

The rule parameters below were chosen on 2011-2021 data and checked on
2022-2024 (see .long-horizon/spy-alert-bot-upgrade/research/SIGNALS.md and
research/r2/SIGNALS_R2.md). They were pre-registered for the 2025-2026 holdout,
which found no direction edge (HOLDOUT_RESULT.md); the bot ships as a "SPY is
moving" feed. The holdout is spent: do not tune them on 2025+ data.
"""
import os


def _env(name, default):
    v = os.environ.get(name)
    return default if v is None or v.strip() == "" else v


def _bool(name, default):
    return str(_env(name, "true" if default else "false")).strip().lower() in ("1", "true", "yes", "on")


# --- Alerting -----------------------------------------------------------
DISCORD_WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK_URL", "")

# --- Market data (free, yfinance) ----------------------------------------
SYMBOL = _env("SYMBOL", "SPY")
VIX_SYMBOL = _env("VIX_SYMBOL", "^VIX")
INTERVAL = "5m"                       # the rules are defined on 5-minute bars
ATR_DAYS = int(_env("ATR_DAYS", 14))  # ATR14% = mean true range / prior close, last 14 completed sessions

# --- Signals (pluggable: comma-separated rule names, see signals.RULES) -----
# Tier A: opening_drive, od_failure. Tier B: trend_continuation. Tier C (FYI):
# the rest. Parameters below are the pre-registered research values (R1-R3).
SIGNALS = [s.strip() for s in _env("SIGNALS", ",".join([
    "opening_drive", "od_failure", "trend_continuation",
    "trend_cont_lowvix", "od_lowvix", "pullback", "pm_break", "pdhl_reclaim", "round_level", "ib_fade",
])).split(",") if s.strip()]
# One switch for the whole tier C (more, smaller-setup alerts; out of sample no
# family, A, B or C, beat a coin flip on direction).
TIER_C_ENABLED = _bool("TIER_C_ENABLED", True)

# Opening drive: at the 5-minute bar closing 10:00 (else 10:30), |close/open - 1| >= OD_K x ATR14%.
OD_K = float(_env("OD_K", 0.35))
VIX_GATE = float(_env("VIX_GATE", 15.0))      # tier A/B need the prior ^VIX close above this
# Opening-drive failure: back through the open by ODF_MARGIN x ATR14% x open, up to the bar closing ODF_DEADLINE.
ODF_MARGIN = float(_env("ODF_MARGIN", 0.15))
ODF_DEADLINE = _env("ODF_DEADLINE", "14:00")
# Trend continuation (tier B): move from the open >= F2_K x ATR14% and close in the outer quarter of the day's range.
F2_K = float(_env("F2_K", 0.5))
# Round-number levels (tier C): SPY multiples of this (index-scale prices use 10x).
ROUND_STEP = float(_env("ROUND_STEP", 1.0))   # $1 levels (was 2.5; user wanted more alerts, 2026-12-14)

# Combining: at most this many alerts a day, none within the cooldown of the
# previous one (od_failure is exempt), none about a bar closing after LAST_ALERT_TIME_ET.
MAX_ALERTS_PER_DAY = int(_env("MAX_ALERTS_PER_DAY", 8))   # was 4 / 30 min until 2026-12-14 (user wanted more alerts)
COOLDOWN_MINUTES = int(_env("COOLDOWN_MINUTES", 15))
FIRST_DECISION_ET = "10:00"
LAST_ALERT_TIME_ET = _env("LAST_ALERT_TIME_ET", "15:30")
# Strength = move SIZE (not confidence), from ATR14%: tiers cut at these values.
# The only label that ordered anything out of sample (2025-26 next-60-min range
# LOW 0.33% / MEDIUM 0.49% / HIGH 0.78%); no tier or rule family had a direction edge.
ATR_TIER_CUTS = (1.1, 1.5)

# The pre-registered scoring bracket (+/- this %, else the close). No longer shown in
# the alert: the holdout found no direction edge to trade on it.
EXIT_BRACKET_PCT = float(_env("EXIT_BRACKET_PCT", 0.3))

# --- Run model --------------------------------------------------------------
# loop (default): .github/workflows/spy_bot.yml keeps one ~5h40m run alive that
#   runs `main.py` (one check) 20 s and 50 s after every 5-minute bar close
#   10:00-15:30 ET (gate.py) and chains the next run; repo public, minutes free.
# budget (archived, archive/workflows/spy_bot_budget_cron.yml): cron every 10 min
#   for a private repo's 2,000-minute budget; each run evaluates every completed
#   bar since the previous run.
# fast: .github/workflows/spy_bot_fast.yml runs `main.py --fast`, one job per day
#   that sleeps until each bar it needs and evaluates it within seconds. Lower
#   latency, but far more Actions minutes: only for a public repo or a
#   self-hosted runner.
# A bar that can only be evaluated later than this after it closed is skipped,
# so the feed never sends a stale "SPY is moving" note. (The pre-2025 research
# saw a direction edge that shrank with delay; the 2025-26 holdout found no
# direction edge at all, so this limit is about freshness, not edge.)
MAX_ALERT_DELAY_MINUTES = float(_env("MAX_ALERT_DELAY_MINUTES", 10))
# Poll yfinance this often while waiting for a just-closed bar to show up.
POLL_SECONDS = float(_env("POLL_SECONDS", 5))
# First poll this many seconds after the bar's close time.
SETTLE_SECONDS = float(_env("SETTLE_SECONDS", 2))
# The scheduled job must be the one meant to start in this ET hour (the
# workflow has two cron lines, one per DST state; the other exits at once).
JOB_START_HOUR_ET = int(_env("JOB_START_HOUR_ET", 9))

# --- Files ----------------------------------------------------------------
LOG_FILE = _env("LOG_FILE", "alerts_log.csv")
STATE_FILE = _env("STATE_FILE", "state.json")
