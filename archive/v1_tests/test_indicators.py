"""
Offline regression test for a real edge-case bug found during a
structural review: indicators._rsi() used to report a flawless,
zero-pullback uptrend as neutral (RSI 50) instead of maximally bullish
(RSI 100), because dividing by an avg_loss of exactly 0 produced NaN,
which a blanket fillna(50) silently papered over as "no signal" instead
of "maximal signal." That NaN-masking bug directly undermined the
soft-floor trend rule in signals.py (which requires RSI > 50 to fire at
all) at exactly the moment the trend is strongest -- a pure uptrend bar
would score RSI 50 and fail to qualify.
"""
import pandas as pd

from indicators import _rsi


def test_indicators():
    # Pure, uninterrupted uptrend: every bar strictly higher than the last,
    # so avg_loss is exactly 0 once the EMA lookback window is full.
    up = pd.Series([100 + i * 0.5 for i in range(30)])
    up_rsi = _rsi(up, 14)
    assert up_rsi.iloc[-1] == 100.0, f"expected RSI 100 on a flawless uptrend, got {up_rsi.iloc[-1]}"
    print(f"Pure uptrend RSI (last bar): {up_rsi.iloc[-1]}")

    # Mirror case: pure, uninterrupted downtrend -- this direction was
    # already correct before the fix (avg_gain hits 0 cleanly, no NaN
    # involved), so this just locks in that it's still correct.
    down = pd.Series([100 - i * 0.5 for i in range(30)])
    down_rsi = _rsi(down, 14)
    assert down_rsi.iloc[-1] == 0.0, f"expected RSI 0 on a flawless downtrend, got {down_rsi.iloc[-1]}"
    print(f"Pure downtrend RSI (last bar): {down_rsi.iloc[-1]}")

    # Genuinely flat series (no movement at all) should still land at the
    # neutral 50 -- distinct from the "real gains, zero losses" case above.
    flat = pd.Series([100.0] * 30)
    flat_rsi = _rsi(flat, 14)
    assert flat_rsi.iloc[-1] == 50.0, f"expected RSI 50 on a flat series, got {flat_rsi.iloc[-1]}"
    print(f"Flat series RSI (last bar): {flat_rsi.iloc[-1]}")

    # A normal, mixed series should stay in-bounds -- sanity check only.
    mixed = pd.Series([100, 101, 100.5, 102, 101, 103, 102.5, 104, 103, 105,
                        104.5, 106, 105, 107, 106.5, 108, 107, 109, 108.5, 110])
    mixed_rsi = _rsi(mixed, 14)
    assert mixed_rsi.between(0, 100).all()
    print(f"Mixed series RSI (last bar): {mixed_rsi.iloc[-1]:.1f}")

    print("\nAll indicator assertions passed.")


if __name__ == "__main__":
    test_indicators()
