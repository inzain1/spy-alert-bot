"""Unit tests for the v2 bot: ATR14% and VIX context, the two rules, the alert text."""
import numpy as np
import pandas as pd
import pytest

import alerts
import config
import data
import signals
from bench.sim import Feed
from bench.synth import make_bars

ET = "America/New_York"


def T(s):
    return pd.Timestamp(s, tz=ET)


def _ctx(atr=1.0, vix=20.0, prev_high=float("nan"), prev_low=float("nan")):
    return data.Context(day=pd.Timestamp("2026-11-23").date(), prev_close=700.0, atr_pct=atr, vix_prev=vix,
                        prev_day=pd.Timestamp("2026-11-20").date(), prev_high=prev_high, prev_low=prev_low)


def _day(closes, op=700.0):
    idx = pd.date_range("2026-11-23 09:30", periods=len(closes), freq="5min", tz=ET)
    c = np.asarray(closes, float)
    return pd.DataFrame({"Open": np.r_[op, c[:-1]], "High": c + .1, "Low": c - .1, "Close": c}, index=idx)


def test_atr14_matches_research_definition(monkeypatch):
    days = pd.bdate_range("2026-10-01", "2026-11-23")
    bars = make_bars(days, seed=3)
    vix = pd.DataFrame({"Open": 20.0, "High": 20.0, "Low": 20.0, "Close": 21.5}, index=days)
    feed = Feed(bars, daily={"^VIX": vix})
    feed.now = T("2026-11-23 09:45")
    monkeypatch.setattr("yfinance.download", feed.yf_download)
    ctx = data.fetch_context(feed.now)
    d = bars[bars.index.date < pd.Timestamp("2026-11-23").date()]
    g = d.groupby(d.index.date).agg(H=("High", "max"), L=("Low", "min"), C=("Close", "last"))
    pc = g.C.shift(1)
    tr = (np.maximum(g.H, pc) - np.minimum(g.L, pc)) / pc
    assert ctx.atr_pct == pytest.approx(100 * tr.iloc[-14:].mean())
    assert ctx.vix_prev == 21.5 and ctx.prev_close == pytest.approx(g.C.iloc[-1])


def _db(closes, vix=20.0, highs=None, lows=None, **kw):
    df = _day(closes)
    if highs is not None:
        df["High"] = highs
    if lows is not None:
        df["Low"] = lows
    return signals.DayBars(df, _ctx(vix=vix, **kw))


def test_opening_drive_threshold_direction_and_vix_split():
    k = config.OD_K
    od, low = signals.OpeningDrive(), signals.OpeningDriveLowVix()
    up = [700.5] * 5 + [700 * (1 + k / 100 + 1e-4)]                          # 6th bar closes at 10:00 (b=5)
    assert od.candidates(_db(up)) == [(5, 1)] and low.candidates(_db(up)) == []
    assert od.candidates(_db(up, vix=15.0)) == [] and low.candidates(_db(up, vix=15.0)) == [(5, 1)]
    assert od.candidates(_db([700.5] * 5 + [700 * (1 + k / 100 - 1e-4)] + [700.5] * 6)) == []
    assert od.candidates(_db([699.5] * 5 + [700 * (1 - k / 100 - 1e-4)])) == [(5, -1)]
    # 10:00 below threshold, 10:30 above -> fires at 10:30 (b=11); only the first checkpoint counts
    late = [700.5] * 11 + [700 * (1 + k / 100 + 1e-4)]
    assert od.candidates(_db(late)) == [(11, 1)]
    both = up + [700.5] * 5 + [700 * (1 - k / 100 - 1e-3)]
    assert od.candidates(_db(both)) == [(5, 1)]


def test_od_failure_margin_window_and_half_day():
    f = signals.OpeningDriveFailure()
    k = config.OD_K
    thr = 700 * (1 - config.ODF_MARGIN / 100)
    head = [700.5] * 5 + [700 * (1 + k / 100 + 1e-3)]
    assert f.candidates(_db(head + [702] * 10 + [thr + 0.01])) == []
    assert f.candidates(_db(head + [702] * 10 + [thr - 0.01])) == [(16, -1)]
    # 14:00 is bar 53 (closes 14:00): a break at 14:00 counts, at 14:05 it does not
    assert f.candidates(_db(head + [702] * 47 + [thr - 0.01])) == [(53, -1)]
    assert f.candidates(_db(head + [702] * 48 + [thr - 0.01])) == []
    assert f.candidates(_db([700.5] * 6 + [thr - 1])) == []                   # needs an opening drive


def test_trend_continuation_rules():
    tc, lv = signals.TrendContinuation(), signals.TrendContLowVix()
    # quiet open (no opening drive), then a rise to 0.51 ATR at 11:00 (b=17), close at the day's high: long at 11:00
    up = [700.1] * 12 + list(np.linspace(700.5, 703.6, 6))
    assert tc.candidates(_db(up)) == [(17, 1)]
    assert lv.candidates(_db(up)) == []                                    # low-VIX twin needs VIX <= 15 ...
    assert lv.candidates(_db(up, vix=14.0)) == []                         # ... and 0.75 ATR
    assert lv.candidates(_db([700.1] * 12 + list(np.linspace(700.5, 705.4, 6)), vix=14.0)) == [(17, 1)]
    assert tc.candidates(_db(up, vix=15.0)) == []
    # not at the edge of the range: no alert
    mid = up[:-1] + [704.2]
    mid[10] = 708.0
    assert tc.candidates(_db(mid, highs=np.array(mid) + .1)) == []
    # suppressed when it repeats today's opening drive direction, not when it opposes it
    od_up = [700.5] * 5 + [703.0] + list(np.linspace(703.1, 704.2, 12))
    assert signals.OpeningDrive().candidates(_db(od_up)) == [(5, 1)]
    assert tc.candidates(_db(od_up)) == []


def test_round_level_uses_spy_step_and_crosses_hold_two_bars(monkeypatch):
    monkeypatch.setattr(config, "ROUND_STEP", 2.5)   # the cases below are written for $2.50 levels
    rl = signals.RoundLevel()
    # SPY crosses 702.50 up at b=7, holds b=8,9 -> decision at b=9 (10:20); day move up so only on VIX <= 15
    c = [701.0] * 7 + [702.6, 702.7, 702.8]
    assert rl.candidates(_db(c, vix=14.0)) == [(9, 1)]
    assert rl.candidates(_db(c, vix=20.0)) == []                             # with the day's move, VIX > 15
    assert rl.candidates(_db([701.0] * 7 + [702.6, 702.4, 702.8], vix=14.0)) == []   # did not hold


def test_combiner_order_cooldown_cap_and_cutoff():
    A, B, C, F = (signals.RULES[n]() for n in ("opening_drive", "trend_continuation", "pullback", "od_failure"))
    t = T("2026-11-23 11:00")
    # higher tier first; same bar, same direction only once
    ranked = sorted([(C, 1), (B, 1)], key=lambda x: signals.TIER_RANK[x[0].tier])
    assert [r.name for r, s in signals.combine(t, ranked, [])] == ["trend_continuation"]
    sent = [{"bar_close": T("2026-11-23 10:50").isoformat(), "direction": "bullish", "kind": "pullback"}]
    assert signals.combine(t, [(B, 1)], sent) == []                          # 10 min < 15 min cooldown
    assert signals.combine(t, [(F, -1)], sent) == [(F, -1)]                  # od_failure is exempt
    assert signals.combine(T("2026-11-23 11:05"), [(B, 1)], sent) == [(B, 1)]
    cap = [{"bar_close": (T("2026-11-23 10:00") + pd.Timedelta(minutes=20 * i)).isoformat(),
            "direction": "bullish", "kind": "x"} for i in range(config.MAX_ALERTS_PER_DAY)]
    assert signals.combine(T("2026-11-23 14:00"), [(F, -1)], cap) == []     # daily cap reached
    assert signals.combine(T("2026-11-23 15:30"), [(C, 1)], []) == [(C, 1)]
    assert signals.combine(T("2026-11-23 15:35"), [(C, 1)], []) == []       # nothing after 15:30


def test_tier_c_switch(monkeypatch):
    monkeypatch.setattr(config, "TIER_C_ENABLED", False)
    assert {r.tier for r in signals.active_rules()} == {"A", "B"}
    monkeypatch.setattr(config, "TIER_C_ENABLED", True)
    assert "C" in {r.tier for r in signals.active_rules()}


def test_candidates_are_causal_bar_by_bar():
    """Recomputing on bars 0..b (as the live job does) gives the same candidates as the full day."""
    days = pd.bdate_range("2026-10-01", "2026-11-23")
    for seed in range(6):
        bars = make_bars(days, seed=seed)
        day = bars[bars.index.date == days[-1].date()]
        ctx = _ctx(atr=0.4, vix=14.0 if seed % 2 else 20.0, prev_high=float(day.High.iloc[0]) + .5,
                   prev_low=float(day.Low.iloc[0]) - .5)
        full = {(r.name, b, s) for r in signals.active_rules() for b, s in r.candidates(signals.DayBars(day, ctx))}
        step = set()
        for b in range(len(day)):
            db = signals.DayBars(day.iloc[:b + 1], ctx)
            step |= {(r.name, b, s) for r, s in signals.candidates_at(db, signals.active_rules(), b)}
        assert step == full


def test_alert_text_is_unmistakable():
    a = signals.Alert(kind="opening_drive", direction="bearish", timestamp=T("2026-11-23 09:55"), price=695.0,
                      open_price=700.0, atr_pct=1.62, vix_prev=24.1, move_pct=-0.714, grade="A", reasons=["x"])
    msg = alerts.format_message(a)
    # C3 (holdout: no rule family beat a coin flip): a "SPY is moving" note; strength = move size
    assert msg.startswith("**SPY moving DOWN | -0.71% from open | move size HIGH | Opening drive | 10:00 ET**")
    assert "Move size: HIGH = ATR14 over 1.5%/day (today 1.62%)" in msg and "VIX close 24.1" in msg
    assert "0.34/0.45/0.68% before 2025" in msg and "0.33/0.49/0.78% in 2025-26" in msg
    assert "No direction edge out of sample (2025-26): this describes the move, it does not predict it." in msg
    assert "0DTE" in msg and "lost money on average" in msg
    half = alerts.format_message(signals.Alert(**{**a.__dict__, "timestamp": T("2026-11-27 10:25")}))
    assert "10:30 ET" in half
    assert signals.Alert(**{**a.__dict__, "atr_pct": 1.0}).size_tier == "LOW"
    assert signals.Alert(**{**a.__dict__, "atr_pct": 1.3}).size_tier == "MEDIUM"
    low = alerts.format_message(signals.Alert(**{**a.__dict__, "atr_pct": 1.0}))
    assert "move size LOW" in low and "ATR14 under 1.1%/day" in low
    c = alerts.format_message(signals.Alert(**{**a.__dict__, "kind": "round_level", "grade": "C"}))
    b = alerts.format_message(signals.Alert(**{**a.__dict__, "kind": "trend_continuation", "grade": "B",
                                                "direction": "bullish", "move_pct": 0.9}))
    assert b.startswith("**SPY moving UP | +0.90% from open | move size HIGH | Trend-day continuation")
    # no direction conviction, trade plan or per-rule record anywhere (refuted out of sample)
    for m in (msg, c, b):
        for bad in ("STRONG", "MODERATE", "WATCH", "CALLS", "PUTS", "bias", "target", "stop", "Tested plan",
                    "points over", "edge of", "Use it for direction", "FYI", "exit by", "small, quick", "worth a"):
            assert bad not in m, (bad, m)
        assert "0DTE" in m and "No direction edge" in m


def test_send_without_webhook_prints_and_never_posts(monkeypatch, capsys):
    monkeypatch.setattr(config, "DISCORD_WEBHOOK_URL", "")
    monkeypatch.setattr("requests.post", lambda *a, **k: pytest.fail("posted"))
    a = signals.Alert(kind="od_failure", direction="bullish", timestamp=T("2026-11-23 11:55"), price=701.0,
                      open_price=700.0, atr_pct=1.2, vix_prev=18.0, move_pct=0.14, grade="A")
    assert alerts.send_alert(a) is False
    assert "SPY moving UP | +0.14% from open | move size MEDIUM | Opening-drive FAILURE" in capsys.readouterr().out


def test_unknown_rule_name_is_rejected(monkeypatch):
    monkeypatch.setattr(config, "SIGNALS", ["opening_drive", "gap_and_go"])
    with pytest.raises(ValueError):
        signals.active_rules()


def test_vix_holiday_row_is_not_a_session(monkeypatch):
    """W3 holdout bug: yfinance ^VIX had a row on Labor Day 2026; the staleness check then rejected the
    data and the bot was silent all of 2026-09-08. A holiday row is ignored; real staleness still blocks."""
    import datetime as dt
    import market_calendar as mc
    days = [d for d in pd.bdate_range("2026-06-01", "2026-09-08") if d.date() != dt.date(2026, 9, 8)]

    def frame(ds, val):
        return pd.DataFrame({"Open": val, "High": val + 1, "Low": val - 1, "Close": val}, index=pd.DatetimeIndex(ds))

    spy_days = [d for d in days if mc.is_trading_day(d.date())]
    vix_days = list(days)                                    # includes 2026-07-03 and 2026-09-07 (holidays)
    vix = frame(vix_days, 20.0)
    vix.loc[pd.Timestamp("2026-09-04"), "Close"] = 17.5      # the real prior session
    vix.loc[pd.Timestamp("2026-09-07"), "Close"] = 99.0      # holiday row: must not be used
    monkeypatch.setattr(data, "_download", lambda sym, interval, period: frame(spy_days, 600.0)
                        if sym == config.SYMBOL else vix)
    ctx = data.fetch_context(pd.Timestamp("2026-09-08 10:00", tz="America/New_York"))
    assert ctx.prev_day == dt.date(2026, 9, 4) and ctx.vix_prev == 17.5
    stale = vix[vix.index < pd.Timestamp("2026-09-04")]
    monkeypatch.setattr(data, "_download", lambda sym, interval, period: frame(spy_days, 600.0)
                        if sym == config.SYMBOL else stale)
    with pytest.raises(data.DataError):
        data.fetch_context(pd.Timestamp("2026-09-08 10:00", tz="America/New_York"))
