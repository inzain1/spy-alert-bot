"""
Live results tracking: the forward-tested counterpart to backtest.py.

When an alert fires, record_open_position() stores its entry price and an
ATR-based target/stop -- the SAME TARGET_STOP_ATR_MULT / MAX_HORIZON_BARS
rules as backtest.py (imported directly, not redefined, so the two never
drift apart). Every subsequent run, check_open_positions() looks at the
latest price data to see whether any open position has hit its target,
hit its stop, or run out its same-day window, and main.py posts a
follow-up Discord message the moment one resolves.

Unlike backtest.py, this can't be curve-fit after the fact: every outcome
here is a real trade being graded forward, in real time, as it happens.
Results accumulate in LIVE_RESULTS_LOG for a genuine track record that
builds alongside -- not instead of -- the periodic historical backtest.
"""
import json
import os

import pandas as pd

from backtest import TARGET_STOP_ATR_MULT, MAX_HORIZON_BARS
from signals import Signal

OPEN_POSITIONS_FILE = "open_positions.json"
LIVE_RESULTS_LOG = "live_results_log.csv"


def load_open_positions() -> list:
    if not os.path.exists(OPEN_POSITIONS_FILE):
        return []
    try:
        with open(OPEN_POSITIONS_FILE) as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return []


def save_open_positions(positions: list) -> None:
    with open(OPEN_POSITIONS_FILE, "w") as f:
        json.dump(positions, f, indent=2, default=str)


def record_open_position(signal: Signal, atr_at_entry: float, filter_verdict: str = "") -> dict:
    direction = 1 if signal.direction == "bullish" else -1
    position = {
        "kind": signal.kind,
        "direction": signal.direction,
        "entry_price": float(signal.price),
        "entry_time": str(signal.timestamp),
        "zone_label": f"{signal.zone.label()} @ {signal.zone.level:.2f}" if signal.zone else None,
        "atr_at_entry": float(atr_at_entry),
        "target": float(signal.price + direction * TARGET_STOP_ATR_MULT * atr_at_entry),
        "stop": float(signal.price - direction * TARGET_STOP_ATR_MULT * atr_at_entry),
        "conviction": int(signal.conviction),
        "filter_verdict": filter_verdict,
    }
    positions = load_open_positions()
    positions.append(position)
    save_open_positions(positions)
    return position


def check_open_positions(df: pd.DataFrame) -> list:
    """Check all currently-open positions against df (recent bars) and
    resolve any that have hit target/stop, or timed out (crossed into a
    new trading day, or MAX_HORIZON_BARS elapsed with no resolution).
    Returns the newly-resolved outcomes; anything still open (including
    positions too fresh to have enough bars yet -- that's a normal,
    expected state, not a failure) gets saved back unresolved."""
    positions = load_open_positions()
    if not positions:
        return []

    still_open = []
    resolved = []

    for pos in positions:
        entry_time = pd.Timestamp(pos["entry_time"])
        after = df[df.index > entry_time]
        if after.empty:
            still_open.append(pos)
            continue

        direction = 1 if pos["direction"] == "bullish" else -1
        entry_day = entry_time.date()
        outcome = None

        for i, (ts, bar) in enumerate(after.iterrows()):
            if ts.date() != entry_day:
                outcome = ("UNDECIDED", ts, float(bar["Close"]))
                break

            hit_target = bar["High"] >= pos["target"] if direction == 1 else bar["Low"] <= pos["target"]
            hit_stop = bar["Low"] <= pos["stop"] if direction == 1 else bar["High"] >= pos["stop"]

            if hit_target and hit_stop:
                # Can't tell intrabar order from OHLC alone -- assume the
                # worse outcome, same convention as backtest.py.
                outcome = ("LOSS", ts, float(bar["Close"]))
                break
            if hit_target:
                outcome = ("WIN", ts, float(bar["Close"]))
                break
            if hit_stop:
                outcome = ("LOSS", ts, float(bar["Close"]))
                break
            if i + 1 >= MAX_HORIZON_BARS:
                outcome = ("UNDECIDED", ts, float(bar["Close"]))
                break

        if outcome:
            result, resolved_at, exit_price = outcome
            resolved.append({**pos, "result": result, "resolved_at": str(resolved_at), "exit_price": exit_price})
        else:
            # Not resolved, but also not timed out -- simply hasn't had
            # enough bars pass yet. Stays open until next cycle.
            still_open.append(pos)

    save_open_positions(still_open)
    return resolved


def log_result(outcome: dict) -> None:
    is_new = not os.path.exists(LIVE_RESULTS_LOG)
    row = {
        "entry_time": outcome["entry_time"],
        "kind": outcome["kind"],
        "direction": outcome["direction"],
        "entry_price": outcome["entry_price"],
        "target": outcome["target"],
        "stop": outcome["stop"],
        "result": outcome["result"],
        "resolved_at": outcome["resolved_at"],
        "exit_price": outcome["exit_price"],
        "conviction": outcome.get("conviction", 0),
        "filter_verdict": outcome.get("filter_verdict", ""),
    }
    pd.DataFrame([row]).to_csv(LIVE_RESULTS_LOG, mode="a", header=is_new, index=False)
