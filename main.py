"""
SPY alert bot v2. Two run models over the same tiered rules (signals.py):

    python main.py            ONE CHECK (run_once). The default workflow
                              (.github/workflows/spy_bot.yml, a self-restarting loop)
                              runs it 20 s and 50 s after every 5-minute bar close
                              (gate.py); the archived budget cron mode runs it every
                              10 minutes. Evaluates every 5-minute bar that closed
                              since the previous check and is still fresh.
    python main.py --fast     FAST mode (.github/workflows/spy_bot_fast.yml): one
                              long job per day that sleeps until each bar closes and
                              evaluates it within seconds. Lower latency, many more
                              Actions minutes (public repo / self-hosted runner only).
    python main.py --dry-run-at "2026-12-08 09:45" [--fast] [--offline]
                              replay a past day on a simulated clock with
                              point-in-time yfinance data; prints the exact Discord
                              message(s); never posts.

Common guarantees (PLAN section 5 must-fail cases):
  - nothing on weekends, NYSE holidays, before the open or after the close
    (including 13:00 half days), see market_calendar.py;
  - no alert from a failed, empty or stale fetch (data.DataError), and none about
    a bar that closed more than MAX_ALERT_DELAY_MINUTES ago;
  - decisions use only bars that closed by the decision time;
  - no repeats: each bar is decided once (state "evaluated"), the combiner allows
    at most MAX_ALERTS_PER_DAY a day with a COOLDOWN_MINUTES gap, and every alert is
    recorded in the state file BEFORE it is sent (a crash after posting never
    leads to a re-send).
"""
from __future__ import annotations

import csv
import json
import os
import re
import sys
import time

import pandas as pd

import config
import market_calendar
from alerts import send_alert
from data import DataError, fetch_context, fetch_today
from signals import BAR, DayBars, active_rules, candidates_at, combine, make_alert, minutes

ET = "America/New_York"


# ------------------------------------------------------------------ state ---
def load_state() -> dict:
    if os.path.exists(config.STATE_FILE):
        try:
            with open(config.STATE_FILE) as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}
    return {}


def save_state(state: dict) -> None:
    d = os.path.dirname(config.STATE_FILE)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = config.STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f, indent=1)
    os.replace(tmp, config.STATE_FILE)


def today_state(day) -> dict:
    s = load_state()
    if s.get("date") != str(day) or not isinstance(s.get("sent", []), list):
        s = {"date": str(day)}
    s.setdefault("sent", [])
    s.setdefault("evaluated", [])
    return s


def log_alert(alert, sent_at, ok: bool) -> None:
    d = os.path.dirname(config.LOG_FILE)
    if d:
        os.makedirs(d, exist_ok=True)
    is_new = not os.path.exists(config.LOG_FILE)
    with open(config.LOG_FILE, "a", newline="") as f:
        w = csv.writer(f)
        if is_new:
            w.writerow(["sent_at", "bar_close", "kind", "tier", "direction", "price", "open", "move_pct",
                        "atr_pct", "vix_prev", "size_tier", "discord_ok"])
        w.writerow([sent_at.isoformat(), alert.bar_close.isoformat(), alert.kind, alert.grade, alert.direction,
                    f"{alert.price:.2f}", f"{alert.open_price:.2f}", f"{alert.move_pct:.3f}",
                    f"{alert.atr_pct:.3f}", f"{alert.vix_prev:.2f}", alert.size_tier, ok])


# ------------------------------------------------------------- shared core ---
def _now(now_fn) -> pd.Timestamp:
    return pd.Timestamp(now_fn()).tz_convert(ET)


def _session_check(now):
    """(bounds, reason). bounds is None if no alert can be sent today any more."""
    bounds = market_calendar.session_bounds(now.date())
    if bounds is None:
        return None, f"{now.date()} is not an NYSE trading day"
    if now >= bounds[1]:
        return None, f"market closed at {bounds[1].strftime('%H:%M')} ET"
    if now < bounds[0]:
        return bounds, "before the open"
    return bounds, ""


def decision_times(day, bounds, rules, ctx) -> list:
    """Every 5-minute bar close a rule that can fire today might decide on."""
    live = [r for r in rules if r.possible(ctx)]
    if not live:
        return []
    t0 = bounds[0] + pd.Timedelta(minutes=minutes(config.FIRST_DECISION_ET) + 0)
    last_m = min(max(r.last_m for r in live), minutes(config.LAST_ALERT_TIME_ET))
    t1 = min(bounds[0] + pd.Timedelta(minutes=last_m), bounds[1])
    return list(pd.date_range(t0, t1, freq="5min")) if t0 <= t1 else []


def _decide(t, bars, rules, ctx, state, now_fn) -> int:
    """Decide on the bar closing at t, using only bars closed by t; send what the combiner allows."""
    day = DayBars(bars[bars.index < t], ctx)
    b = day.n - 1
    cands = candidates_at(day, rules, b)
    sent = 0
    for rule, s in combine(t, cands, state["sent"]):
        alert = make_alert(day, rule, b, s)
        sent_at = _now(now_fn)
        state["sent"].append({"kind": rule.name, "tier": rule.tier, "direction": alert.direction,
                              "bar_close": t.isoformat(), "price": round(alert.price, 4),
                              "sent_at": sent_at.isoformat()})
        save_state(state)  # BEFORE sending: a crash after the post must not lead to a re-send
        ok = send_alert(alert)
        log_alert(alert, sent_at, ok)
        sent += 1
        print(f"[main] SENT tier {rule.tier} {rule.name} {alert.direction} @ {alert.price:.2f} "
              f"(bar {t.strftime('%H:%M')}, sent {sent_at.strftime('%H:%M:%S')}, discord_ok={ok})")
    if cands and not sent:
        print(f"[main] {t.strftime('%H:%M')}: {[(r.name, s) for r, s in cands]} held back (cooldown/cap/time).")
    return sent


# ----------------------------------------------------------- budget mode ---
def run_once(now_fn=None) -> int:
    """One scheduled check (budget mode). Never sleeps. Returns alerts sent."""
    now_fn = now_fn or (lambda: pd.Timestamp.now(tz=ET))
    now = _now(now_fn)
    bounds, why = _session_check(now)
    if bounds is None or why:
        print(f"[main] {why} -- nothing to do.")
        return 0
    day = now.date()
    state = today_state(day)
    rules = active_rules()
    late = pd.Timedelta(minutes=config.MAX_ALERT_DELAY_MINUTES)
    try:
        ctx = fetch_context(now)
    except DataError as exc:
        print(f"[main] no alerts: {exc}")
        return 0
    done = set(state["evaluated"])
    due = [t for t in decision_times(day, bounds, rules, ctx) if t <= now and t.isoformat() not in done]
    if not due:
        print(f"[main] nothing due (ATR14 {ctx.atr_pct:.2f}%, prior VIX {ctx.vix_prev:.2f}).")
        return 0
    try:
        bars = fetch_today(now)
    except DataError as exc:
        print(f"[main] no alerts this run: {exc}")
        return 0
    sent = 0
    for t in due:
        if now - t > late:
            print(f"[main] {t.strftime('%H:%M')} bar closed {(now - t).total_seconds() / 60:.1f} min ago "
                  f"(limit {config.MAX_ALERT_DELAY_MINUTES:g}) -- skipped, no stale alert.")
        elif (t - BAR) not in bars.index:
            print(f"[main] {t.strftime('%H:%M')} bar missing from the feed (newest "
                  f"{bars.index[-1].strftime('%H:%M')}) -- will retry next run while fresh.")
            continue
        else:
            sent += _decide(t, bars, rules, ctx, state, now_fn)
        state["evaluated"].append(t.isoformat())
    save_state(state)
    print(f"[main] run done: {sent} alert(s).")
    return sent


# ------------------------------------------------------------- fast mode ---
def cron_start_et(cron: str, now: pd.Timestamp):
    """ET time at which `cron` (a "M H * * dow" line, UTC) fired on now's UTC date."""
    parts = (cron or "").split()
    if len(parts) != 5 or not re.fullmatch(r"\d+", parts[0]) or not re.fullmatch(r"\d+", parts[1]):
        return None
    d = now.tz_convert("UTC")
    return pd.Timestamp(d.year, d.month, d.day, int(parts[1]), int(parts[0]), tz="UTC").tz_convert(ET)


def run_day(now_fn=None, sleep_fn=None, schedule: str | None = None) -> int:
    """The whole day in one job (fast mode). Returns alerts sent."""
    now_fn = now_fn or (lambda: pd.Timestamp.now(tz=ET))
    sleep_fn = sleep_fn or time.sleep
    now = _now(now_fn)
    schedule = os.environ.get("SCHEDULE_CRON", "") if schedule is None else schedule
    if schedule:
        fired = cron_start_et(schedule, now)
        if fired is not None and fired.hour != config.JOB_START_HOUR_ET:
            print(f"[main] cron '{schedule}' is the {fired.strftime('%H:%M')} ET slot today (DST twin) -- exiting.")
            return 0
    bounds, why = _session_check(now)
    if bounds is None:
        print(f"[main] {why} -- exiting.")
        return 0
    day = now.date()
    rules = active_rules()
    state = today_state(day)
    try:
        ctx = fetch_context(now)
    except DataError as exc:
        print(f"[main] no alerts today: {exc}")
        return 0
    times = decision_times(day, bounds, rules, ctx)
    print(f"[main] {day}: ATR14 {ctx.atr_pct:.2f}%, prior VIX close {ctx.vix_prev:.2f} ({ctx.prev_day}); "
          f"watching {len(times)} bar closes" + (f" {times[0]:%H:%M}-{times[-1]:%H:%M}" if times else ""))
    late = pd.Timedelta(minutes=config.MAX_ALERT_DELAY_MINUTES)
    done = set(state["evaluated"])
    sent = 0
    for t in times:
        if t.isoformat() in done:
            continue
        now = _now(now_fn)
        if now > t + late:
            print(f"[main] {t.strftime('%H:%M')} bar: too late to evaluate ({now.strftime('%H:%M:%S')}) -- skipped.")
            continue
        wake = t + pd.Timedelta(seconds=config.SETTLE_SECONDS)
        if now < wake:
            sleep_fn((wake - now).total_seconds())
        bars, why = None, ""
        while True:
            now = _now(now_fn)
            if now > t + late:
                print(f"[main] {t.strftime('%H:%M')} bar: not available within "
                      f"{config.MAX_ALERT_DELAY_MINUTES:g} min ({why}) -- skipped, no stale alert.")
                break
            try:
                b = fetch_today(now)
                if (t - BAR) in b.index:
                    bars = b
                    break
                why = f"newest completed bar is {b.index[-1].strftime('%H:%M')}"
            except DataError as exc:
                why = str(exc)
            sleep_fn(config.POLL_SECONDS)
        if bars is not None:
            sent += _decide(t, bars, rules, ctx, state, now_fn)
            state["evaluated"].append(t.isoformat())
            save_state(state)
    save_state(state)
    print(f"[main] done for {day}: {sent} alert(s).")
    return sent


if __name__ == "__main__":
    fast = "--fast" in sys.argv
    if "--dry-run-at" in sys.argv:
        from bench.dryrun import dry_run
        dry_run(sys.argv[sys.argv.index("--dry-run-at") + 1], fast=fast, offline="--offline" in sys.argv)
    elif fast:
        run_day()
    else:
        run_once()
