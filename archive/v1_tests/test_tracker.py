"""
Offline validation for tracker.py using the same synthetic price series as
the other tests -- no network call needed. Checks the three outcomes a
tracked position can resolve to:

  1. WIN -- opened right before the engineered bounce/rally, should hit
     its target as price runs.
  2. Still open -- opened but not enough future bars exist yet in the
     data window; must NOT be misreported as resolved.
  3. UNDECIDED -- opened right at the end of day 1, so the very next bar
     (day 2's open) immediately crosses the day boundary with neither
     target nor stop touched yet.
"""
import os

from backtest import TARGET_STOP_ATR_MULT
from indicators import add_core_indicators
from signals import Signal
from test_pipeline import make_synthetic_bars
from tracker import (
    OPEN_POSITIONS_FILE, LIVE_RESULTS_LOG,
    check_open_positions, load_open_positions, log_result, record_open_position,
)


def _cleanup():
    for f in (OPEN_POSITIONS_FILE, LIVE_RESULTS_LOG):
        if os.path.exists(f):
            os.remove(f)


def test_tracker():
    _cleanup()
    df = make_synthetic_bars()
    df = add_core_indicators(df)
    bars_per_day = 78

    # --- Case 1: WIN -- open right at the bounce low, before the rally ---
    bounce_idx = bars_per_day + 17  # matches the engineered dip bottom
    entry_bar = df.iloc[bounce_idx]
    win_signal = Signal(
        kind="bounce", direction="bullish", price=float(entry_bar["Close"]),
        zone=None, reasons=["test fixture"], timestamp=df.index[bounce_idx],
    )
    record_open_position(win_signal, float(entry_bar["ATR"]))

    # --- Case 3: UNDECIDED -- open on the very last bar of day 1 ---
    day1_last_idx = bars_per_day - 1
    entry_bar_d1 = df.iloc[day1_last_idx]
    undecided_signal = Signal(
        kind="trend", direction="bullish", price=float(entry_bar_d1["Close"]),
        zone=None, reasons=["test fixture"], timestamp=df.index[day1_last_idx],
    )
    record_open_position(undecided_signal, float(entry_bar_d1["ATR"]))

    # --- Case 2: still open -- a position entered on the dataset's very
    # last bar has no future bars at all yet. Recorded separately so it
    # doesn't get entangled with the day-boundary check below (case 3's
    # entry is on day 1's last bar, and *any* day-2 bar in the window --
    # which the WIN case's window necessarily includes, since the bounce
    # itself happens on day 2 -- would otherwise resolve it immediately).
    last_bar = df.iloc[-1]
    still_open_signal = Signal(
        kind="breakout", direction="bearish", price=float(last_bar["Close"]),
        zone=None, reasons=["test fixture"], timestamp=df.index[-1],
    )
    record_open_position(still_open_signal, float(last_bar["ATR"]))

    assert len(load_open_positions()) == 3, "expected all three positions recorded as open"

    resolved_early = check_open_positions(df)
    still_open_after = load_open_positions()
    print(f"After full-dataset check: {len(resolved_early)} resolved, {len(still_open_after)} still open")
    assert len(still_open_after) == 1 and still_open_after[0]["kind"] == "breakout", \
        "the just-opened position should remain open -- no future bars exist for it yet"

    resolved = resolved_early
    print(f"Resolved: {[(o['kind'], o['direction'], o['result']) for o in resolved]}")

    assert len(resolved) == 2, f"expected both positions to resolve, got {len(resolved)}"
    by_kind = {o["kind"]: o for o in resolved}

    assert by_kind["bounce"]["result"] == "WIN", by_kind["bounce"]
    assert by_kind["bounce"]["exit_price"] >= by_kind["bounce"]["target"] - 1e-6, \
        "WIN outcome's exit price should be at/above its target"

    assert by_kind["trend"]["result"] == "UNDECIDED", by_kind["trend"]
    # The position opened on day 1's last bar; day 2's first bar should be
    # the resolving bar, and it must fall on a different calendar date.
    entry_day = df.index[day1_last_idx].date()
    import pandas as pd
    resolved_day = pd.Timestamp(by_kind["trend"]["resolved_at"]).date()
    assert resolved_day != entry_day, "UNDECIDED should resolve on the day *after* entry"

    assert len(load_open_positions()) == 1, "only the just-opened (unresolvable-yet) position should remain"

    for outcome in resolved:
        log_result(outcome)
    assert os.path.exists(LIVE_RESULTS_LOG), "log_result should create the CSV"
    with open(LIVE_RESULTS_LOG) as f:
        lines = f.readlines()
    assert len(lines) == 3, f"expected header + 2 rows, got {len(lines)} lines"

    print("\nAll tracker assertions passed.")
    _cleanup()


if __name__ == "__main__":
    test_tracker()
