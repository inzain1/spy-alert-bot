"""
Entry point: fetch data -> compute indicators/zones -> detect signals ->
dedupe against recent alert history -> send to Discord -> log locally.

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
from alerts import send_alert
from data import fetch_bars, is_market_hours
from indicators import add_core_indicators, build_zones
from signals import detect_signals


def load_state() -> dict:
    if os.path.exists(config.STATE_FILE):
        with open(config.STATE_FILE) as f:
            return json.load(f)
    return {"last_alerts": {}}  # dedup_key -> ISO timestamp


def save_state(state: dict) -> None:
    with open(config.STATE_FILE, "w") as f:
        json.dump(state, f)


def log_alert(signal) -> None:
    is_new = not os.path.exists(config.LOG_FILE)
    with open(config.LOG_FILE, "a", newline="") as f:
        writer = csv.writer(f)
        if is_new:
            writer.writerow(["timestamp", "kind", "direction", "price", "zone_label", "zone_level", "reasons"])
        writer.writerow([
            signal.timestamp,
            signal.kind,
            signal.direction,
            f"{signal.price:.2f}",
            signal.zone.label() if signal.zone else "",
            f"{signal.zone.level:.2f}" if signal.zone else "",
            " | ".join(signal.reasons),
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
    zones = build_zones(df)
    signals = detect_signals(df, zones)

    if not signals:
        print(f"[main] No signals this cycle ({len(df)} bars, {len(zones)} zones).")
        return 0

    state = load_state()
    last_alerts = state["last_alerts"]
    cooldown = timedelta(minutes=config.COOLDOWN_MINUTES)
    sent = 0

    for signal in signals:
        key = signal.dedup_key()
        last_fired = last_alerts.get(key)
        if last_fired:
            elapsed = datetime.now().timestamp() - last_fired
            if elapsed < cooldown.total_seconds():
                continue

        ok = send_alert(signal)
        log_alert(signal)
        last_alerts[key] = datetime.now().timestamp()
        sent += 1
        print(f"[main] Sent: {signal.kind}/{signal.direction} @ {signal.price:.2f} (discord_ok={ok})")

    save_state(state)
    print(f"[main] Done: {sent} alert(s) sent, {len(signals) - sent} suppressed by cooldown.")
    return sent


if __name__ == "__main__":
    force = "--force-off-hours" in sys.argv
    run_once(force_off_hours=force)
