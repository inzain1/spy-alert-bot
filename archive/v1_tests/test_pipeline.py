"""
Offline smoke test for the indicator/signal pipeline, using a synthetic
price series instead of a live network call (useful in sandboxed/offline
environments, and as a sanity check whenever you tweak config.py).

Builds two fake trading days: day 1 chops in a range to establish
support/resistance levels; day 2 opens, dips to test support, bounces
with a volume spike, then trends up. Asserts that at least one bounce
and one trend signal fire, and that everything runs without errors.
"""
import numpy as np
import pandas as pd

from indicators import add_core_indicators, build_zones
from signals import detect_signals


def to_ohlcv(closes, idx, rng, vol_base=1_000_000, spike_at=None, wick_down_at=None):
    opens = np.roll(closes, 1)
    opens[0] = closes[0]
    highs = np.maximum(opens, closes) + rng.uniform(0.02, 0.15, len(closes))
    lows = np.minimum(opens, closes) - rng.uniform(0.02, 0.15, len(closes))
    vols = rng.uniform(vol_base * 0.7, vol_base * 1.1, len(closes))
    if spike_at:
        for i in spike_at:
            vols[i] *= 2.5
    if wick_down_at:
        for i, extra in wick_down_at.items():
            lows[i] -= extra
    return pd.DataFrame({"Open": opens, "High": highs, "Low": lows, "Close": closes, "Volume": vols}, index=idx)


def make_synthetic_bars() -> pd.DataFrame:
    rng = np.random.default_rng(7)
    bars_per_day = 78  # 6.5h / 5m
    idx = pd.date_range("2026-08-13 09:30", periods=bars_per_day, freq="5min", tz="America/New_York")
    idx2 = pd.date_range("2026-08-14 09:30", periods=bars_per_day, freq="5min", tz="America/New_York")

    # Day 1: chop between 640 and 645 to build swing levels.
    day1_close = 642 + 2.5 * np.sin(np.linspace(0, 6 * np.pi, bars_per_day)) + rng.normal(0, 0.15, bars_per_day)
    df1 = to_ohlcv(day1_close, idx, rng)
    prior_day_low = float(df1["Low"].min())

    # Day 2: open near prior close, dip down to actually *pierce* the prior
    # day's low (a level that's known from the open -- unlike an intraday
    # swing point, it doesn't suffer fractal-confirmation lag), then bounce
    # hard with a volume spike, then grind higher (trend).
    #
    # Using the prior day's low specifically (rather than a same-day swing
    # low) matters for the test: a same-day swing low needs a few bars
    # *after* it to confirm as a zone at all, so price has usually already
    # moved on by the time it's "official" -- prior-day/opening-range
    # levels don't have that lag, which is exactly why they tend to be the
    # more reliable early-session zones in practice.
    bounce_target = prior_day_low - 0.35
    dip = np.linspace(642, bounce_target + 0.15, 18)
    bounce = np.linspace(bounce_target + 0.15, 643.5, 17)

    # A real uptrend isn't a straight line -- it's a series of up-legs with
    # small pullbacks, which keeps RSI oscillating in the 50-75 "healthy
    # trend" band instead of pinning at 95+ (an unrealistic artifact of a
    # perfectly smooth ramp, and not something the bounded RSI rule should
    # be expected to fire on anyway).
    n_trend = bars_per_day - 35
    steps = rng.normal(0.09, 0.05, n_trend)
    steps[rng.random(n_trend) < 0.25] *= -1.4  # occasional small pullback
    trend = 643.5 + np.cumsum(steps)
    day2_close = np.concatenate([dip, bounce, trend]) + rng.normal(0, 0.04, bars_per_day)

    # Extra downward wick on the dip's final bar so its Low actually
    # pierces the prior-day-low zone before closing back above it. Keep
    # volume elevated through the whole trend leg (not just the start) so
    # there's always a stretch where RSI is in the 50-75 band *and* volume
    # confirms at the same time.
    df2 = to_ohlcv(
        day2_close, idx2, rng,
        spike_at=list(range(16, 22)) + list(range(35, 78)),
        wick_down_at={17: 0.5},
    )

    return pd.concat([df1, df2])


def test_pipeline():
    df = make_synthetic_bars()
    print(f"Synthetic bars: {len(df)}")

    df = add_core_indicators(df)
    print("Indicator columns:", [c for c in df.columns if c not in ("Open", "High", "Low", "Close", "Volume")])
    assert df["VWAP"].notna().any()
    assert df["RSI"].between(0, 100).all()

    zones = build_zones(df)
    print(f"Zones found: {len(zones)}")
    for z in zones:
        print(f"  {z.label():>20s}  {z.level:8.2f}  touches={z.touches}")
    assert zones, "expected at least one support/resistance zone"

    all_signals = []
    # Walk forward bar-by-bar over day 2 to simulate how the live bot sees
    # one new bar at a time, not the whole dataset at once.
    bars_per_day = 78
    for cutoff in range(bars_per_day + 10, len(df) + 1):
        window = df.iloc[:cutoff]
        window_zones = build_zones(window)
        sigs = detect_signals(window, window_zones)
        # Regression check for the gap-open dedup fix: a single
        # detect_signals() call must never return more than one signal
        # for the same (kind, direction) -- multiple zones crossed at
        # once should already be collapsed to one representative signal.
        seen = [(s.kind, s.direction) for s in sigs]
        assert len(seen) == len(set(seen)), f"duplicate (kind, direction) in one call: {seen}"
        all_signals.extend(sigs)

    print(f"\nTotal signal-events across the walk-forward test: {len(all_signals)}")
    kinds = {}
    for s in all_signals:
        kinds.setdefault((s.kind, s.direction), 0)
        kinds[(s.kind, s.direction)] += 1
    for k, v in kinds.items():
        print(f"  {k}: {v}")
    for s in all_signals[:3]:
        print(f"\nExample signal: {s.kind}/{s.direction} @ {s.price:.2f}")
        for r in s.reasons:
            print(f"  - {r}")

    assert any(s.kind == "bounce" and s.direction == "bullish" for s in all_signals), \
        "expected the engineered support bounce to be detected"
    assert any(s.kind == "trend" and s.direction == "bullish" for s in all_signals), \
        "expected the engineered uptrend to be detected"

    print("\nAll assertions passed.")


if __name__ == "__main__":
    test_pipeline()
