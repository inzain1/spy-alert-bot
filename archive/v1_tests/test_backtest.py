"""
Offline validation for backtest.py, same spirit as test_pipeline.py: uses
the synthetic price series (engineered support bounce -> sustained
uptrend) instead of a live network call, and checks that the win/loss
grading logic actually behaves the way it's supposed to -- not just that
it runs without crashing.
"""
import pandas as pd

from backtest import run_backtest_on_df, summarize, print_report, TARGET_STOP_ATR_MULT
from indicators import add_core_indicators
from test_pipeline import make_synthetic_bars


def test_backtest():
    df = make_synthetic_bars()
    df = add_core_indicators(df)

    outcomes = run_backtest_on_df(df)
    print(f"Signals evaluated: {len(outcomes)}")
    assert outcomes, "expected at least one signal to be generated and evaluated"

    results = summarize(outcomes)
    print(results.to_string(index=False))
    print_report(results)

    # The synthetic day-2 bounce is followed by a sustained ~8-point rally
    # -- comfortably more than TARGET_STOP_ATR_MULT * ATR -- so the
    # bullish bounce/breakout signals fired during/after it should resolve
    # as WIN, not LOSS or UNDECIDED. If this ever fails after a genuine
    # logic change to backtest.py, that's worth investigating; if it fails
    # after only touching signals.py/indicators.py, the fixture in
    # test_pipeline.py may need re-tuning the same way it did originally.
    bullish_rows = results[(results["direction"] == "bullish") & (results["price"] < 641)]
    assert not bullish_rows.empty, "expected bullish signals near the bounce low to exist"
    assert (bullish_rows["result"] == "WIN").any(), "expected at least one early bullish signal to resolve as a WIN"

    # Sanity check on the grading mechanics themselves: every decided
    # outcome must have hit its target/stop distance in the recorded
    # direction, and bars_to_resolve should be a small positive int.
    decided = [o for o in outcomes if o.result != "UNDECIDED"]
    for o in decided:
        assert o.bars_to_resolve is not None and o.bars_to_resolve > 0
        if o.result == "WIN":
            assert o.mfe_atr >= TARGET_STOP_ATR_MULT - 1e-6
        else:
            assert o.mae_atr >= TARGET_STOP_ATR_MULT - 1e-6

    print("\nAll backtest assertions passed.")


if __name__ == "__main__":
    test_backtest()
