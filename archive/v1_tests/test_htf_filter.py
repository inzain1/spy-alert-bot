"""
Offline validation for the higher-timeframe trend filter (indicators.htf_trend
+ signals._apply_htf_filter). No network call needed.

Two levels of check:
  1. Unit-level: htf_trend() against hand-built uptrend / downtrend / choppy /
     too-short synthetic series.
  2. Unit-level: _apply_htf_filter() against hand-built Signal lists, checking
     that it only touches the kinds in config.HTF_FILTER_KINDS (trend, by
     default -- bounce is deliberately exempt, see config.py for why) and
     that a "neutral" reading never filters anything.
  3. Regression: re-run the shared synthetic pipeline (test_pipeline.py) with
     the filter enabled and confirm it never *increases* the signal count,
     and that the engineered bullish support bounce -- which a naive,
     unscoped version of this filter was found to wrongly suppress during
     development -- still survives.
"""
import numpy as np
import pandas as pd

import config
from indicators import Zone, add_core_indicators, build_zones, htf_trend
from signals import Signal, _apply_htf_filter, detect_signals
from test_pipeline import make_synthetic_bars


def _trend_series(start, per_bar_move, n=180, noise=0.01, seed=1):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2026-08-14 09:30", periods=n, freq="5min", tz="America/New_York")
    closes = start + np.arange(n) * per_bar_move + rng.normal(0, noise, n)
    opens = np.roll(closes, 1)
    opens[0] = closes[0]
    highs = np.maximum(opens, closes) + 0.02
    lows = np.minimum(opens, closes) - 0.02
    vols = rng.uniform(900_000, 1_100_000, n)
    return pd.DataFrame({"Open": opens, "High": highs, "Low": lows, "Close": closes, "Volume": vols}, index=idx)


def _choppy_series(n=180, seed=2):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2026-08-14 09:30", periods=n, freq="5min", tz="America/New_York")
    closes = 640 + 1.5 * np.sin(np.linspace(0, 10 * np.pi, n)) + rng.normal(0, 0.05, n)
    opens = np.roll(closes, 1)
    opens[0] = closes[0]
    highs = np.maximum(opens, closes) + 0.02
    lows = np.minimum(opens, closes) - 0.02
    vols = rng.uniform(900_000, 1_100_000, n)
    return pd.DataFrame({"Open": opens, "High": highs, "Low": lows, "Close": closes, "Volume": vols}, index=idx)


def _bar(rsi=60, close=640.0):
    return {"RSI": rsi, "Close": close}


def test_htf_filter():
    # --- htf_trend() unit checks -------------------------------------------
    up = _trend_series(start=630.0, per_bar_move=0.08)   # steady climb over 180 bars
    assert htf_trend(up) == "bullish", htf_trend(up)
    print("Uptrend series ->", htf_trend(up))

    down = _trend_series(start=650.0, per_bar_move=-0.08)  # steady decline
    assert htf_trend(down) == "bearish", htf_trend(down)
    print("Downtrend series ->", htf_trend(down))

    chop = _choppy_series()
    assert htf_trend(chop) == "neutral", htf_trend(chop)
    print("Choppy series ->", htf_trend(chop))

    short = up.iloc[:10]  # nowhere near enough bars to resample into HTF_EMA_SLOW+1 bars
    assert htf_trend(short) == "neutral", htf_trend(short)
    print("Too-short series ->", htf_trend(short))

    # --- _apply_htf_filter() unit checks ------------------------------------
    bull_trend = Signal(kind="trend", direction="bullish", price=640.0, zone=None, reasons=["r"])
    bear_trend = Signal(kind="trend", direction="bearish", price=640.0, zone=None, reasons=["r"])
    bull_bounce = Signal(
        kind="bounce", direction="bullish", price=640.0,
        zone=Zone(639.5, "prior_day_low"), reasons=["r"],
    )
    bear_breakout = Signal(
        kind="breakout", direction="bearish", price=640.0,
        zone=Zone(640.5, "prior_day_high"), reasons=["r"],
    )

    # htf == "bullish": the bearish trend signal is dropped (kind is in the
    # default HTF_FILTER_KINDS = {"trend"}), but bounce/breakout of any
    # direction pass through untouched since their kind isn't gated.
    survivors = _apply_htf_filter([bull_trend, bear_trend, bull_bounce, bear_breakout], "bullish")
    kinds_dirs = {(s.kind, s.direction) for s in survivors}
    assert ("trend", "bearish") not in kinds_dirs, kinds_dirs
    assert ("trend", "bullish") in kinds_dirs, kinds_dirs
    assert ("bounce", "bullish") in kinds_dirs, kinds_dirs
    assert ("breakout", "bearish") in kinds_dirs, "breakout is not gated by default -- should survive"
    survived_trend = next(s for s in survivors if s.kind == "trend")
    assert any("trend agrees" in r for r in survived_trend.reasons), survived_trend.reasons
    print("\nbullish htf survivors:", kinds_dirs)

    # htf == "neutral": nothing gets filtered, regardless of kind.
    all_four = [bull_trend, bear_trend, bull_bounce, bear_breakout]
    survivors = _apply_htf_filter(all_four, "neutral")
    assert len(survivors) == 4, survivors
    print("neutral htf survivors: all", len(survivors), "signals pass through")

    # --- Regression via the shared synthetic pipeline -----------------------
    df = make_synthetic_bars()
    df = add_core_indicators(df)
    bars_per_day = 78

    def walk_forward(filter_enabled: bool):
        config.HTF_FILTER_ENABLED = filter_enabled
        out = []
        for cutoff in range(bars_per_day + 10, len(df) + 1):
            window = df.iloc[:cutoff]
            window_zones = build_zones(window)
            out.extend(detect_signals(window, window_zones))
        return out

    original = config.HTF_FILTER_ENABLED
    try:
        without_filter = walk_forward(False)
        with_filter = walk_forward(True)
    finally:
        config.HTF_FILTER_ENABLED = original

    print(f"\nSignals without HTF filter: {len(without_filter)}")
    print(f"Signals with HTF filter:    {len(with_filter)}")
    assert len(with_filter) <= len(without_filter), \
        "the filter should never let more signals through than the unfiltered run"

    # The engineered bullish support bounce is the whole point of this
    # fixture -- scoping the filter to trend-only (excluding bounce) must
    # keep it intact. This is a direct regression check for the bug caught
    # during development, where a blanket (unscoped) version of this filter
    # wrongly ate this exact signal.
    assert any(s.kind == "bounce" and s.direction == "bullish" for s in with_filter), \
        "the engineered support bounce should survive the (bounce-exempt) HTF filter"
    print("Engineered bullish support bounce: survived the HTF filter, as expected.")

    print("\nAll HTF filter assertions passed.")


if __name__ == "__main__":
    test_htf_filter()


def test_htf_filter_on_when_env_is_empty():
    """The weekly scheduled backtest passes HTF_FILTER_ENABLED="" (workflow input
    unset); that must mean the default (on), like the live bot."""
    import os
    import subprocess
    import sys
    from pathlib import Path

    import config
    code_dir = Path(config.__file__).resolve().parent
    for value, expected in (("", "True"), ("true", "True"), ("false", "False"), (None, "True")):
        env = {k: v for k, v in os.environ.items() if k != "HTF_FILTER_ENABLED"}
        if value is not None:
            env["HTF_FILTER_ENABLED"] = value
        out = subprocess.run([sys.executable, "-c", "import config; print(config.HTF_FILTER_ENABLED)"],
                             cwd=code_dir, env=env, capture_output=True, text=True, check=True).stdout.strip()
        assert out == expected, (value, out)
