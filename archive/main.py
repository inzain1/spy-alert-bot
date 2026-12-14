"""
Entry point: fetch data -> compute indicators/zones -> detect signals ->
dedupe against recent alert history -> send to Discord -> log locally.
Also checks any previously-opened positions (see tracker.py) against
fresh data every cycle and posts a follow-up result the moment one
resolves -- that's the live, forward-tested counterpart to backtest.py.

Designed to run as a short-lived process on a schedule (see
.github/workflows/spy_bot.yml for a free GitHub Actions cron setup), not
as a long-running always-on loop -- each run does one check and exits.
State (what's already been alerted, and when) persists to STATE_FILE
between runs so cron invocations don't spam duplicate alerts.
"""
import csv
import json
import os
import sys
from datetime import timedelta

import pandas as pd

import config
from alerts import filter_verdict, send_alert, send_result
from data import fetch_bars, is_market_hours, stale_reason
from indicators import add_core_indicators, build_zones
from signals import detect_signals
from tracker import check_open_positions, log_result, record_open_position

ET = "America/New_York"


def load_state() -> dict:
    if os.path.exists(config.STATE_FILE):
        with open(config.STATE_FILE) as f:
            return json.load(f)
    return {"last_alerts": {}}  # dedup_key -> ISO timestamp


def save_state(state: dict) -> None:
    with open(config.STATE_FILE, "w") as f:
        json.dump(state, f)


def log_alert(signal, verdict: str) -> None:
    is_new = not os.path.exists(config.LOG_FILE)
    with open(config.LOG_FILE, "a", newline="") as f:
        writer = csv.writer(f)
        if is_new:
            writer.writerow([
                "timestamp", "kind", "direction", "price", "zone_label", "zone_level",
                "reasons", "conviction", "conviction_reasons", "filter_verdict",
            ])
        writer.writerow([
            signal.timestamp,
            signal.kind,
            signal.direction,
            f"{signal.price:.2f}",
            signal.zone.label() if signal.zone else "",
            f"{signal.zone.level:.2f}" if signal.zone else "",
            " | ".join(signal.reasons),
            signal.conviction,
            " | ".join(signal.conviction_reasons),
            verdict,
        ])


def on_cooldown(signal, last_alerts: dict, now_ts: float, cooldown_s: float, zone_tol: float) -> bool:
    """True if the same setup -- same kind and direction, and the same zone
    (or both zone-less) -- was alerted less than cooldown_s ago.

    Zones are rebuilt from scratch every run and a merged zone's level drifts
    by a few cents as swing points come and go, so "same zone" means within
    zone_tol (ATR * ZONE_MERGE_ATR_MULT: levels that close would have been
    merged into one zone anyway), not an exact match of the rounded level in
    the key (audit S6: 623 distinct keys for 952 zone alerts)."""
    for key, fired in last_alerts.items():
        if now_ts - fired >= cooldown_s:
            continue
        kind, direction, level = (key.split(":", 2) + ["", ""])[:3]
        if kind != signal.kind or direction != signal.direction:
            continue
        if signal.zone is None or level == "none":
            if signal.zone is None and level == "none":
                return True
            continue
        try:
            if abs(float(level) - signal.zone.level) <= zone_tol:
                return True
        except ValueError:
            continue
    return False


def run_once(force_off_hours: bool = False, now=None) -> int:
    """One scheduled check. `now` defaults to the wall clock (tests and the
    replay harness simulate it). --force-off-hours (manual testing only) skips
    the market-hours and stale-data guards."""
    now = pd.Timestamp.now(tz=ET) if now is None else pd.Timestamp(now).tz_convert(ET)
    if not force_off_hours and not is_market_hours(now):
        print("[main] Market closed (NYSE calendar: weekend/holiday, before 9:30 or after the close) -- skipping.")
        return 0

    df = fetch_bars(now=now)
    if df.empty or len(df) < 30:
        print("[main] No/insufficient data returned this cycle -- skipping.")
        return 0

    why_stale = stale_reason(df, now, config.MAX_BAR_AGE_MINUTES)
    if why_stale and not force_off_hours:
        print(f"[main] Stale data ({why_stale}) -- skipping, no alerts from old prices.")
        return 0

    df = add_core_indicators(df)

    # Resolve any previously-opened positions against fresh data first --
    # this happens every cycle regardless of whether a new signal fires.
    resolved = check_open_positions(df)
    for outcome in resolved:
        ok = send_result(outcome)
        log_result(outcome)
        print(f"[main] Resolved: {outcome['kind']}/{outcome['direction']} -> {outcome['result']} (discord_ok={ok})")

    state = load_state()
    bar_id = str(df.index[-1])
    if state.get("last_bar") == bar_id and not force_off_hours:
        # A late or doubled scheduled run, or a feed that has not moved on:
        # this exact bar was already checked, so anything it fires was
        # already sent (or deliberately suppressed) last time.
        print(f"[main] Bar {bar_id} was already evaluated by an earlier run -- skipping.")
        return 0

    zones = build_zones(df)
    signals = detect_signals(df, zones)
    state["last_bar"] = bar_id

    sent = 0
    if signals:
        last_alerts = state.setdefault("last_alerts", {})
        cooldown_s = timedelta(minutes=config.COOLDOWN_MINUTES).total_seconds()
        atr_now = df["ATR"].iloc[-1]
        zone_tol = atr_now * config.ZONE_MERGE_ATR_MULT
        # forget keys older than a day so state.json stays small
        for k in [k for k, t in last_alerts.items() if now.timestamp() - t > 86400]:
            del last_alerts[k]

        for signal in signals:
            if on_cooldown(signal, last_alerts, now.timestamp(), cooldown_s, zone_tol):
                continue

            # Record + save BEFORE sending: if the run dies after the post, the
            # next run must not send the same alert again (audit T5).
            last_alerts[signal.dedup_key()] = now.timestamp()
            save_state(state)
            verdict, _ = filter_verdict(signal)
            ok = send_alert(signal)
            log_alert(signal, verdict)
            record_open_position(signal, atr_now, verdict)
            sent += 1
            print(f"[main] Sent: {signal.kind}/{signal.direction} @ {signal.price:.2f} "
                  f"(discord_ok={ok}, filter={verdict})")

        print(f"[main] Done: {sent} alert(s) sent, {len(signals) - sent} suppressed by cooldown.")
    else:
        print(f"[main] No new signals this cycle ({len(df)} bars, {len(zones)} zones).")
    save_state(state)

    if resolved:
        print(f"[main] {len(resolved)} open position(s) resolved this cycle.")

    return sent


if __name__ == "__main__":
    force = "--force-off-hours" in sys.argv
    run_once(force_off_hours=force)
