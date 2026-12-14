"""
Offline validation for the 0-10 conviction score added to Signal (see
signals._score_conviction). Two levels of check:

  1. Unit-level: call _score_conviction() directly with hand-built
     "strong setup" vs "weak setup" inputs and confirm scores land in
     [0, 10] and the strong setup scores meaningfully higher -- this is
     the actual behavior the feature is supposed to have, tested without
     relying on noisy random-walk synthetic price data to produce it.
  2. Integration-level: run the real detect_signals() pipeline over the
     shared synthetic dataset (same fixture used by test_pipeline.py) and
     confirm every real Signal that fires carries a well-formed conviction
     score and a 3-line breakdown (volume / momentum / structure).
"""
import config
from indicators import Zone, add_core_indicators, build_zones
from signals import Signal, _score_conviction, detect_signals
from test_pipeline import make_synthetic_bars


def _bar(rsi: float, close: float) -> dict:
    return {"RSI": rsi, "Close": close}


def test_conviction():
    atr = 1.0
    zone = Zone(level=640.0, kind="prior_day_low", touches=5)

    # --- Unit-level: zone-based (bounce/breakout) setups -------------------
    strong_bar = _bar(rsi=70, close=zone.level + 2.0 * atr)  # big RSI push, clean break away from a well-touched zone
    strong_score, strong_reasons = _score_conviction("bullish", strong_bar, atr, zone, vol_ratio=3.0)

    weak_zone = Zone(level=640.0, kind="prior_day_low", touches=1)
    weak_bar = _bar(rsi=52, close=weak_zone.level + 0.1 * atr)  # barely-there RSI edge, barely cleared the zone
    weak_score, weak_reasons = _score_conviction("bullish", weak_bar, atr, weak_zone, vol_ratio=1.31)

    print(f"Strong zone setup: {strong_score}/10")
    for r in strong_reasons:
        print(f"  - {r}")
    print(f"Weak zone setup:   {weak_score}/10")
    for r in weak_reasons:
        print(f"  - {r}")

    assert 0 <= strong_score <= 10, strong_score
    assert 0 <= weak_score <= 10, weak_score
    assert len(strong_reasons) == 3 and len(weak_reasons) == 3, "expected volume/momentum/structure breakdown lines"
    assert strong_score > weak_score, \
        f"expected the clean, well-confirmed setup to outscore the barely-qualifying one ({strong_score} vs {weak_score})"
    assert strong_score >= 7, f"expected the strong setup to land in medium/high territory, got {strong_score}"
    assert weak_score <= 3, f"expected the weak setup to land low, got {weak_score}"

    # --- Unit-level: trend setups (no zone -- EMA/VWAP spread instead) -----
    wide_bar = _bar(rsi=68, close=650.0)
    wide_score, wide_reasons = _score_conviction(
        "bullish", wide_bar, atr, None, vol_ratio=2.5,
        ema_fast=648.0, ema_slow=647.0, vwap=646.0,  # 2.0x ATR spread, full stack -> established trend
    )
    tight_bar = _bar(rsi=51, close=650.0)
    tight_score, tight_reasons = _score_conviction(
        "bullish", tight_bar, atr, None, vol_ratio=1.32,
        ema_fast=647.1, ema_slow=647.0, vwap=647.0,  # 0.1x ATR spread, barely stacked -> fresh/wobbly
    )
    print(f"\nWide-spread trend setup:  {wide_score}/10")
    for r in wide_reasons:
        print(f"  - {r}")
    print(f"Tight-spread trend setup: {tight_score}/10")
    for r in tight_reasons:
        print(f"  - {r}")

    assert 0 <= wide_score <= 10 and 0 <= tight_score <= 10
    assert wide_score > tight_score, \
        f"expected the wider, more established trend stack to outscore the barely-formed one ({wide_score} vs {tight_score})"

    # --- Unit-level: trend volume scale is NOT anchored to the old gate ----
    # Real bug found live: every trend alert's volume sub-score read 0-1/10
    # despite genuinely varied 0.5x-0.8x readings, because the volume score
    # was still anchored to VOLUME_CONFIRM_MULT (1.3x) -- a threshold that
    # only zone-based (bounce/breakout) signals are actually gated on.
    # Trend signals fire with no volume gate at all (see detect_signals),
    # so ordinary, average volume must NOT floor out at 0 here.
    avg_vol_bar = _bar(rsi=55, close=650.0)
    avg_vol_score, avg_vol_reasons = _score_conviction(
        "bullish", avg_vol_bar, atr, None, vol_ratio=1.0,  # exactly average volume -- the normal case for an ungated trend signal
        ema_fast=648.0, ema_slow=647.0, vwap=646.0,
    )
    assert not any("Volume 0/10" in r for r in avg_vol_reasons), \
        f"average volume (1.0x) should not floor the trend volume sub-score at 0: {avg_vol_reasons}"
    below_gate_bar = _bar(rsi=55, close=650.0)
    below_gate_score, below_gate_reasons = _score_conviction(
        "bullish", below_gate_bar, atr, None, vol_ratio=0.7,  # below the old 1.3x gate, but a real, non-trivial reading
        ema_fast=648.0, ema_slow=647.0, vwap=646.0,
    )
    assert not any("Volume 0/10" in r for r in below_gate_reasons), \
        f"0.7x volume should not floor the trend volume sub-score at 0 either: {below_gate_reasons}"
    # Zone-based (bounce/breakout) signals are still volume-gated in
    # detect_signals, so their scale should still floor near the gate --
    # confirm the split didn't accidentally loosen that side too.
    barely_gated_zone_bar = _bar(rsi=55, close=zone.level + 0.1)
    barely_gated_score, barely_gated_reasons = _score_conviction(
        "bullish", barely_gated_zone_bar, atr, zone, vol_ratio=1.31,  # just barely past the 1.3x gate
    )
    assert any("Volume 0/10" in r for r in barely_gated_reasons), \
        f"a zone-based signal barely past the volume gate should still floor near 0: {barely_gated_reasons}"
    print(f"\nAverage-volume trend (1.0x): {avg_vol_reasons[0]}")
    print(f"Below-gate trend (0.7x):     {below_gate_reasons[0]}")
    print(f"Barely-gated zone (1.31x):   {barely_gated_reasons[0]}")

    # --- Unit-level: soft-floor trend lean, no full stack yet --------------
    # signals.py's trend rule now only requires Close > EMA_fast and RSI >
    # 50 to fire at all (see detect_signals) -- the full EMA-fast/
    # EMA-slow/VWAP stack is no longer mandatory, just a conviction boost.
    # Same RSI, volume, and EMA-fast/VWAP spread in both cases below --
    # only ema_slow's position changes, which is exactly what flips
    # full_stack in _score_conviction. This isolates that one effect and
    # confirms the broken-stack lean still scores validly, just lower.
    lean_bar = _bar(rsi=55, close=650.0)
    lean_score, lean_reasons = _score_conviction(
        "bullish", lean_bar, atr, None, vol_ratio=1.0,
        ema_fast=649.0, ema_slow=649.5, vwap=647.0,  # ema_slow > ema_fast -- stack order broken
    )
    stacked_bar = _bar(rsi=55, close=650.0)
    stacked_score, stacked_reasons = _score_conviction(
        "bullish", stacked_bar, atr, None, vol_ratio=1.0,
        ema_fast=649.0, ema_slow=648.0, vwap=647.0,  # same EMA_fast/VWAP spread, Close > EMA_fast > EMA_slow > VWAP holds
    )
    assert any("partial stack only" in r for r in lean_reasons), lean_reasons
    assert any("full EMA/VWAP stack confirmed" in r for r in stacked_reasons), stacked_reasons
    assert stacked_score > lean_score, \
        f"expected the fully-stacked setup to outscore the broken-stack lean of the same spread ({stacked_score} vs {lean_score})"
    print(f"\nUnstacked lean (floor only, same spread): {lean_score}/10")
    print(f"Full stack confirmed, same spread:         {stacked_score}/10")

    # --- Integration-level: real pipeline over synthetic data --------------
    df = make_synthetic_bars()
    df = add_core_indicators(df)
    bars_per_day = 78

    all_signals: list[Signal] = []
    for cutoff in range(bars_per_day + 10, len(df) + 1):
        window = df.iloc[:cutoff]
        window_zones = build_zones(window)
        all_signals.extend(detect_signals(window, window_zones))

    assert all_signals, "expected at least one signal from the shared synthetic fixture"
    for s in all_signals:
        assert isinstance(s.conviction, int), f"conviction should be an int, got {type(s.conviction)}"
        assert 0 <= s.conviction <= 10, f"conviction out of range: {s.conviction} on {s.kind}/{s.direction}"
        assert len(s.conviction_reasons) == 3, \
            f"expected 3 breakdown lines (volume/momentum/structure), got {len(s.conviction_reasons)}"

    scores = [s.conviction for s in all_signals]
    print(f"\n{len(all_signals)} real signals from the walk-forward run; "
          f"conviction range {min(scores)}-{max(scores)}, avg {sum(scores) / len(scores):.1f}")

    print("\nAll conviction assertions passed.")


if __name__ == "__main__":
    test_conviction()
