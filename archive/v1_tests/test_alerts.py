"""
Offline validation for alerts.py's backtest-context lookup and embed
formatting. No network call and no real Discord webhook needed -- this
only tests format_embed()/backtest_context_line(), never send_alert().
"""
import json
import os

from indicators import Zone
from signals import Signal

STATS_PATH = "backtest_stats.json"  # matches alerts._BACKTEST_STATS_FILE


def _make_signal(kind="bounce", direction="bullish", conviction=0) -> Signal:
    return Signal(
        kind=kind, direction=direction, price=640.12,
        zone=Zone(level=639.80, kind="prior_day_low", touches=3),
        reasons=["Price tested prior day low near 639.80 and closed back above it"],
        timestamp="2026-08-14 11:10:00-04:00",
        conviction=conviction, conviction_reasons=["fixture"],
    )


def _entry(n, decided, win_rate, mfe=1.0, mae=1.0) -> dict:
    """A schema-v2 by_signal entry (see backtest.build_stats_summary): blanket
    stats plus the same numbers for every conviction tier."""
    stats = {"n": n, "decided": decided, "win_rate": win_rate, "avg_mfe_atr": mfe, "avg_mae_atr": mae}
    return {**stats, "tiers": {t: dict(stats) for t in ("low", "medium", "high")}}


def _write_stats(by_signal: dict) -> None:
    stats = {
        "generated_at": "2026-08-15T22:00:00+00:00",
        "period": "60d",
        "interval": "5m",
        "target_stop_atr_mult": 1.0,
        "min_sample_for_display": 10,
        "overall": {"n": 100, "decided": 90, "win_rate": 47.0},
        "by_signal": by_signal,
    }
    with open(STATS_PATH, "w") as f:
        json.dump(stats, f)


def test_alerts():
    # Import here (after cwd is set up) so the module-level constant in
    # alerts.py resolves relative to this test's working directory.
    import alerts

    # Case 1: no stats file at all yet (fresh repo, backtest never run).
    if os.path.exists(STATS_PATH):
        os.remove(STATS_PATH)
    line = alerts.backtest_context_line(_make_signal())
    assert "No backtest run yet" in line, line
    print("Case 1 (no file):", line)

    # Case 2: stats file exists but has no entry for this signal type.
    _write_stats({"trend_bearish": _entry(20, 18, 55.0, 1.0, 0.8)})
    line = alerts.backtest_context_line(_make_signal("bounce", "bullish"))
    assert "No backtest history yet for this specific signal type" in line, line
    print("Case 2 (no matching entry):", line)

    # Case 3: entry exists but sample size is below the display threshold.
    _write_stats({"bounce_bullish": _entry(5, 4, 75.0, 1.1, 0.5)})
    line = alerts.backtest_context_line(_make_signal("bounce", "bullish"))
    assert "too few to trust a win rate yet" in line, line
    print("Case 3 (low sample):", line)

    # Case 4: a real, sufficiently-sampled entry -- the normal path.
    _write_stats({"bounce_bullish": _entry(482, 429, 47.1, 0.79, 0.92)})
    line = alerts.backtest_context_line(_make_signal("bounce", "bullish"))
    assert "47.1% win rate over 429 decided low-conviction signals" in line, line
    assert "50% is breakeven" in line, line
    print("Case 4 (normal):", line)

    # format_embed() should stay well-formed with the new field included.
    embed = alerts.format_embed(_make_signal("bounce", "bullish"), alerts.option_leg_note(_make_signal("bounce", "bullish")))
    field_names = [f["name"] for f in embed["fields"]]
    assert "Backtested track record" in field_names, field_names
    assert embed["fields"][field_names.index("Backtested track record")]["value"] == line
    print("\nformat_embed field order:", field_names)

    # "Time (ET, bar close)" should show the bar's CLOSE time (open + one
    # interval), not the open time signal.timestamp actually holds -- a
    # real bug found live: displaying the open time made every alert look
    # like it arrived "5 minutes late" even though it fired right on
    # schedule (main.py only acts on a bar once it's fully closed).
    time_field = next(f for f in embed["fields"] if f["name"].startswith("Time (ET"))
    assert time_field["name"] == "Time (ET, bar close)", time_field
    assert time_field["value"] == "2026-08-14 11:15:00", \
        f"expected the 11:10 bar-open fixture timestamp shown as its 11:15 close (5m interval), got {time_field}"
    print("Time field:", time_field)

    # Conviction field: present, titled with the score, body has the
    # volume/momentum/structure breakdown lines (see signals._score_conviction).
    conviction_field_names = [n for n in field_names if n.startswith("Conviction:")]
    assert len(conviction_field_names) == 1, field_names
    assert "Why it fired" in field_names and field_names.index(conviction_field_names[0]) > field_names.index("Why it fired")
    assert field_names.index(conviction_field_names[0]) < field_names.index("Backtested track record")

    # _conviction_label banding.
    assert alerts._conviction_label(10) == "High"
    assert alerts._conviction_label(8) == "High"
    assert alerts._conviction_label(7) == "Medium"
    assert alerts._conviction_label(5) == "Medium"
    assert alerts._conviction_label(4) == "Low"
    assert alerts._conviction_label(0) == "Low"
    print("Conviction field:", conviction_field_names[0])

    # --- filter_verdict(): PASS / FAIL / UNDECIDED -------------------------
    # UNDECIDED: no stats file at all.
    os.remove(STATS_PATH)
    verdict, detail = alerts.filter_verdict(_make_signal("bounce", "bullish", conviction=9))
    assert verdict == "UNDECIDED", (verdict, detail)
    print("\nfilter_verdict, no stats file:", verdict, "-", detail)

    # UNDECIDED: entry exists but sample too small to trust.
    _write_stats({"bounce_bullish": _entry(5, 4, 90.0, 1.1, 0.5)})
    verdict, detail = alerts.filter_verdict(_make_signal("bounce", "bullish", conviction=9))
    assert verdict == "UNDECIDED", (verdict, detail)
    print("filter_verdict, low sample:      ", verdict, "-", detail)

    # FAIL: win rate is comfortably sampled but below FILTER_MIN_WIN_RATE (55%),
    # even though conviction clears its own bar.
    _write_stats({"bounce_bullish": _entry(400, 350, 47.0, 0.8, 0.9)})
    verdict, detail = alerts.filter_verdict(_make_signal("bounce", "bullish", conviction=9))
    assert verdict == "FAIL", (verdict, detail)
    assert "win rate" in detail.lower(), detail
    print("filter_verdict, low win rate:    ", verdict, "-", detail)

    # FAIL: win rate clears the bar but conviction (0, the default) doesn't.
    _write_stats({"bounce_bullish": _entry(400, 350, 60.0, 1.2, 0.6)})
    verdict, detail = alerts.filter_verdict(_make_signal("bounce", "bullish", conviction=0))
    assert verdict == "FAIL", (verdict, detail)
    assert "conviction" in detail.lower(), detail
    print("filter_verdict, low conviction:  ", verdict, "-", detail)

    # PASS: both bars cleared.
    verdict, detail = alerts.filter_verdict(_make_signal("bounce", "bullish", conviction=8))
    assert verdict == "PASS", (verdict, detail)
    print("filter_verdict, both clear:      ", verdict, "-", detail)

    # The PASS case should show up in the embed too -- checkmark in the
    # title, and a leading "Filter: PASS" field.
    pass_signal = _make_signal("bounce", "bullish", conviction=8)
    embed = alerts.format_embed(pass_signal, alerts.option_leg_note(pass_signal))
    assert "✅" in embed["title"], embed["title"]
    pass_field_names = [f["name"] for f in embed["fields"]]
    assert pass_field_names[0] == "Filter: PASS", pass_field_names
    print("PASS embed title:", embed["title"])

    os.remove(STATS_PATH)
    print("\nAll alerts assertions passed.")


if __name__ == "__main__":
    test_alerts()
