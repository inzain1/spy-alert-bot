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
from datetime import datetime, timedelta

import config
from alerts import filter_verdict, send_alert, send_result
from data import fetch_bars, is_market_hours
from indicators import add_core_indicators, build_zones
from signals import detect_signals
from tracker import check_open_positions, log_result, record_open_position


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


def run_once(force_off_hours: bool = False) -> int:
    if not force_off_hours and not is_market_hours():
        print("[main] Outside regular market hours (9:30-16:00 ET, Mon-Fri) -- skipping.")
        return 0

    df = fetch_bars()
    if df.empty or len(df) < 30:
        print("[main] No/insufficient data returned this cycle -- skipping.")
        return 0

    df = add_core_indicators(df)

    # Resolve any previously-opened positions against fresh data first --
    # this happens every cycle regardless of whether a new signal fires.
    resolved = check_open_positions(df)
    for outcome in resolved:
        ok = send_result(outcome)
        log_result(outcome)
        print(f"[main] Resolved: {outcome['kind']}/{outcome['direction']} -> {outcome['result']} (discord_ok={ok})")

    zones = build_zones(df)
    signals = detect_signals(df, zones)

    sent = 0
    if signals:
        state = load_state()
        last_alerts = state["last_alerts"]
        cooldown = timedelta(minutes=config.COOLDOWN_MINUTES)
        atr_now = df["ATR"].iloc[-1]

        for signal in signals:
            key = signal.dedup_key()
            last_fired = last_alerts.get(key)
            if last_fired:
                elapsed = datetime.now().timestamp() - last_fired
                if elapsed < cooldown.total_seconds():
                    continue

            verdict, _ = filter_verdict(signal)
            ok = send_alert(signal)
            log_alert(signal, verdict)
            record_open_position(signal, atr_now, verdict)
            last_alerts[key] = datetime.now().timestamp()
            sent += 1
            print(f"[main] Sent: {signal.kind}/{signal.direction} @ {signal.price:.2f} "
                  f"(discord_ok={ok}, filter={verdict})")

        save_state(state)
        print(f"[main] Done: {sent} alert(s) sent, {len(signals) - sent} suppressed by cooldown.")
    else:
        print(f"[main] No new signals this cycle ({len(df)} bars, {len(zones)} zones).")

    if resolved:
        print(f"[main] {len(resolved)} open position(s) resolved this cycle.")

    return sent


if __name__ == "__main__":
    force = "--force-off-hours" in sys.argv
    run_once(force_off_hours=force)
