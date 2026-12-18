"""Real-time mode (realtime.py + rt_signals.py): schedule, one post per trigger, no stale
posts, missing-key warning. Synthetic bars, nothing is fetched or posted."""
import datetime as dt

import numpy as np
import pandas as pd
import pytest

import realtime
import rt_signals

ET = realtime.ET


def T(s):
    return dt.datetime.fromisoformat(s).replace(tzinfo=ET)


def day_bars(day="2026-11-24", breakout_at=40, n=390):
    """Flat-ish morning inside 600..601, then a step to 601.6 at `breakout_at` (opening range breakout)."""
    idx = pd.date_range(T(f"{day} 09:30"), periods=n, freq="1min")
    rng = np.random.default_rng(0)
    c = 600.5 + rng.uniform(-0.3, 0.3, n)
    c[breakout_at:] = 601.6 + np.arange(n - breakout_at) * 0.0005   # +0.18%: a breakout, not a "fast move"
    o = np.r_[c[0], c[:-1]]
    return pd.DataFrame({"o": o, "h": np.maximum(o, c) + 0.02, "l": np.minimum(o, c) - 0.02,
                         "c": c, "v": np.full(n, 1000.0)}, index=idx)


def snaps(shift=0.0):
    """Fake Alpaca snapshots: SPY +1%, 9 of the 10 biggest stocks green, all sectors up but healthcare."""
    pct = {"SPY": 1.0, **{s: 1.5 for s in realtime.market.BIG}, "NVDA": -0.5,
           **{s: 1.0 for s in realtime.market.SECTORS}, "XLV": -0.3, "SMH": 0.9, "IGV": 2.1}
    return {k: {"latestTrade": {"p": 100 * (1 + (v + shift) / 100)}, "prevDailyBar": {"c": 100.0}}
            for k, v in pct.items()}


@pytest.fixture
def live(tmp_path, monkeypatch):
    monkeypatch.setenv("APCA_API_KEY_ID", "k")
    monkeypatch.setenv("APCA_API_SECRET_KEY", "s")
    monkeypatch.setattr(realtime, "STATE_FILE", tmp_path / "s.json")
    monkeypatch.setattr(realtime, "LOG_FILE", tmp_path / "l.csv")
    monkeypatch.setattr(realtime, "RESULTS_FILE", tmp_path / "r.csv")
    monkeypatch.setattr(realtime, "LEVELS_FILE", tmp_path / "lv.csv")
    monkeypatch.setattr(realtime.market, "fetch_snapshots", lambda *a, **k: snaps())
    posted = []
    monkeypatch.setattr(realtime, "post", lambda p: posted.append(p) or True)
    monkeypatch.setattr(realtime, "fetch_prev_day", lambda day: {"h": 610.0, "l": 590.0})
    return posted


def test_schedule_every_minute_in_session_only():
    assert realtime.next_check(T("2026-11-24 09:00")) == T("2026-11-24 09:31:08")
    assert realtime.next_check(T("2026-11-24 10:15:09")) == T("2026-11-24 10:16:08")
    assert realtime.next_check(T("2026-11-24 16:00:09")) is None           # after the close
    assert realtime.next_check(T("2026-11-28 10:00")) is None              # Saturday
    assert realtime.next_check(T("2026-11-26 10:00")) is None              # Thanksgiving
    assert realtime.check_times(dt.date(2026, 11, 27))[-1] == T("2026-11-27 13:00:08")   # half day
    assert len(realtime.check_times(dt.date(2026, 11, 24))) == 390


def test_posts_each_trigger_once_as_it_happens(live, monkeypatch):
    bars = day_bars()
    monkeypatch.setattr(realtime, "fetch_today", lambda day: bars)
    for t in realtime.check_times(dt.date(2026, 11, 24)):
        realtime.run_once(t)
    titles = [p["embeds"][0]["title"] for p in live if "embeds" in p and "flags" not in p]
    expected = rt_signals.combine(rt_signals.triggers(bars, {"h": 610.0, "l": 590.0}, rt_signals.DEFAULT),
                                  rt_signals.DEFAULT)
    assert len(titles) == len(expected) >= 1
    assert any("Bullish | Opening range breakout" in s for s in titles)
    assert len(set(titles)) == len(titles)


def test_first_post_comes_right_after_the_breakout_bar(live, monkeypatch):
    bars = day_bars(breakout_at=40)
    monkeypatch.setattr(realtime, "fetch_today", lambda day: bars)
    realtime.run_once(T("2026-11-24 10:10:08"))        # bar 39 closed, breakout bar 40 not yet
    assert not any("Opening range breakout" in p["embeds"][0]["title"] for p in live if "embeds" in p)
    realtime.run_once(T("2026-11-24 10:11:08"))        # bar 40 (10:10-10:11) has closed
    assert any("Opening range breakout" in p["embeds"][0]["title"] for p in live if "embeds" in p)


def test_missed_checks_do_not_post_stale_alerts(live, monkeypatch):
    bars = day_bars(breakout_at=40)
    monkeypatch.setattr(realtime, "fetch_today", lambda day: bars)
    realtime.run_once(T("2026-11-24 11:30:08"))        # first check 80 minutes after the breakout
    assert not any("Opening range breakout" in p["embeds"][0]["title"] for p in live if "embeds" in p)


def test_missing_alpaca_key_warns_once_a_day(tmp_path, monkeypatch):
    monkeypatch.delenv("APCA_API_KEY_ID", raising=False)
    monkeypatch.setattr(realtime, "STATE_FILE", tmp_path / "s.json")
    posted = []
    monkeypatch.setattr(realtime, "post", lambda p: posted.append(p) or True)
    for t in ("2026-11-24 10:00:08", "2026-11-24 10:01:08"):
        realtime.run_once(T(t))
    assert len(posted) == 1 and "Alpaca key is missing" in posted[0]["content"]


def test_rejected_alpaca_key_warns_once_a_day(live, monkeypatch):
    import requests

    def reject(day):
        r = requests.Response(); r.status_code = 401
        raise requests.HTTPError("401 Unauthorized", response=r)
    monkeypatch.setattr(realtime, "fetch_today", reject)
    for t in ("2026-11-24 10:00:08", "2026-11-24 10:01:08"):
        realtime.run_once(T(t))
    assert len(live) == 1 and "rejected the API key" in live[0]["content"]


def test_exhaustion_at_the_high_fires_after_a_peak_on_fading_volume():
    """Rally to a new high of the day on normal volume, volume dries up near the high,
    then a bar closes below the last two lows -> one bearish exhaustion alert at that bar."""
    n = 90
    idx = pd.date_range(T("2026-11-24 09:30"), periods=n, freq="1min")
    c = np.r_[np.linspace(600, 602, 60), [602.05, 602.1, 602.08, 602.12, 602.1, 602.09, 602.11, 602.1, 602.08, 602.1],
              [601.7], np.full(n - 71, 601.6)]
    o = np.r_[c[0], c[:-1]]
    v = np.r_[np.full(60, 1000.0), np.full(10, 400.0), [900.0], np.full(n - 71, 800.0)]
    bars = pd.DataFrame({"o": o, "h": np.maximum(o, c) + 0.01, "l": np.minimum(o, c) - 0.01, "c": c, "v": v}, index=idx)
    tr = [x for x in rt_signals.triggers(bars, None, rt_signals.DEFAULT) if x[2].startswith("Exhaustion")]
    assert tr == [(70, -1, "Exhaustion at the high")]


def test_each_alert_is_scored_like_the_backtest_and_one_summary_after_the_close(live, monkeypatch):
    import csv
    bars = day_bars()
    monkeypatch.setattr(realtime, "fetch_today", lambda day: bars)
    for t in realtime.check_times(dt.date(2026, 11, 24)):
        realtime.run_once(t)
    realtime.run_once(T("2026-11-24 16:05:00"))                 # a late extra check sends nothing new
    alerts = [p for p in live if "embeds" in p and "flags" not in p]
    summaries = [p for p in live if "SPY bot today" in p.get("content", "")]
    assert len(summaries) == 1
    with realtime.RESULTS_FILE.open() as f:
        got = [r["result"] for r in csv.DictReader(f)]
    expected = [realtime.RESULT_NAME[rt_signals.resolve(bars, i, d, final=True)]
                for i, d, k in rt_signals.combine(rt_signals.triggers(bars, {"h": 610.0, "l": 590.0},
                                                                       rt_signals.DEFAULT), rt_signals.DEFAULT)]
    assert len(got) == len(alerts) and sorted(got) == sorted(expected)
    assert f"{len(alerts)} alert" in summaries[0]["content"]


def test_resolve_waits_until_the_move_is_decided():
    bars = day_bars(breakout_at=40)
    flat = bars.iloc[:45]                                        # 4 bars after an alert at bar 40, no +-0.2% yet
    assert rt_signals.resolve(flat, 40, 1, final=False) is None
    assert rt_signals.resolve(flat, 40, 1, final=True) == 0.5


def test_each_alert_says_where_the_setup_fails():
    bars = day_bars(breakout_at=40)
    prev = {"h": 610.0, "l": 590.0}
    orh = bars["h"].iloc[:15].max()
    e = realtime.build_embed("Opening range breakout", 1, bars, 40, prev, rt_signals.DEFAULT)
    f = {x["name"]: x["value"] for x in e["fields"]}
    assert f["Setup fails if"] == f"SPY closes below {orh * 0.999:.2f} (0.1% past the opening range high, {orh:.2f})."
    e = realtime.build_embed("Broke below yesterday's low", -1, bars, 40, prev, rt_signals.DEFAULT)
    assert {x["name"]: x["value"] for x in e["fields"]}["Setup fails if"] == \
        "SPY closes above 590.59 (0.1% past yesterday's low, 590.00)."
    e = realtime.build_embed("Exhaustion at the high", -1, bars, 40, prev, rt_signals.DEFAULT)
    hi = bars["h"].iloc[:41].max()
    assert {x["name"]: x["value"] for x in e["fields"]}["Setup fails if"] == f"SPY closes above {hi * 1.001:.2f} (0.1% past today's high, {hi:.2f})."
    for kind in realtime.HISTORY:                       # every trigger has a level
        d = -1 if any(w in kind for w in ("down", "below", "Lost", "high")) and "above" not in kind else 1
        e = realtime.build_embed(kind, d, bars, 40, prev, rt_signals.DEFAULT)
        assert "Setup fails if" in {x["name"] for x in e["fields"]}, kind


def test_yesterday_request_never_reaches_into_today(monkeypatch):
    """15 Dec 2026: a bare-date end made Alpaca refuse the SIP request (403) and every check crashed."""
    seen = []
    def fake(params):
        seen.append(params)
        if params["feed"] == "sip":
            import requests
            r = requests.Response(); r.status_code = 403
            raise requests.HTTPError("403 Forbidden", response=r)
        return [{"t": "2026-12-14T05:00:00Z", "h": 701.0, "l": 690.0}]
    monkeypatch.setattr(realtime, "_get_bars", fake)
    prev = realtime.fetch_prev_day(dt.date(2026, 12, 15))
    assert prev == {"h": 701.0, "l": 690.0, "date": "2026-12-14", "feed": "iex"}      # falls back to IEX
    assert all(p["end"] == "2026-12-14T23:59:00Z" for p in seen)                    # never into today


def test_a_crashing_check_still_runs_the_other_triggers_and_warns_once(live, monkeypatch):
    bars = day_bars()
    monkeypatch.setattr(realtime, "fetch_today", lambda day: bars)
    monkeypatch.setattr(realtime, "fetch_prev_day", lambda day: (_ for _ in ()).throw(RuntimeError("403")))
    realtime.run_once(T("2026-11-24 10:11:08"))            # yesterday unavailable: no crash
    assert any("Opening range breakout" in p["embeds"][0]["title"] for p in live if "embeds" in p)
    monkeypatch.setattr(realtime, "run_once", lambda: (_ for _ in ()).throw(ValueError("boom")))
    for _ in range(2):
        with pytest.raises(ValueError):
            realtime.run_once_safe()
    assert sum("a check failed" in p.get("content", "") for p in live) == 1


def test_slow_slide_reports_from_open_and_new_low_of_the_day():
    """15 Dec 2026: SPY slid ~1% slowly and no sharp-move trigger fired. A steady slide must now report
    'Down 0.5% from open' and, after the low held for 20+ minutes, 'New low of the day'."""
    n = 120
    idx = pd.date_range(T("2026-11-24 09:30"), periods=n, freq="1min")
    c = np.r_[np.linspace(600.0, 597.5, 40), np.full(40, 597.6), np.linspace(597.4, 596.0, 40)]
    o = np.r_[c[0], c[:-1]]
    bars = pd.DataFrame({"o": o, "h": np.maximum(o, c) + 0.01, "l": np.minimum(o, c) - 0.01, "c": c,
                         "v": np.full(n, 1000.0)}, index=idx)
    kinds = [k for i, d, k in rt_signals.triggers(bars, None, rt_signals.DEFAULT)]
    assert "Down 0.5% from open" in kinds and "New low of the day" in kinds
    assert all(d < 0 for i, d, k in rt_signals.triggers(bars, None, rt_signals.DEFAULT) if k in
               ("Down 0.5% from open", "New low of the day"))


def test_dashboard_gets_each_alerts_fail_level_and_when_it_broke(live, monkeypatch, tmp_path):
    import csv
    monkeypatch.setattr(realtime, "LEVELS_FILE", tmp_path / "lv.csv")
    bars = day_bars(breakout_at=40)
    bars.iloc[120:, bars.columns.get_loc("c")] = 599.0           # back below the opening range high
    bars["l"] = np.minimum(bars["l"], bars["c"] - 0.02)
    monkeypatch.setattr(realtime, "fetch_today", lambda day: bars)
    for t in realtime.check_times(dt.date(2026, 11, 24))[:130]:
        realtime.run_once(t)
    rows = list(csv.DictReader((tmp_path / "lv.csv").open()))
    orb = [r for r in rows if r["kind"] == "Opening range breakout"]
    assert [r["event"] for r in orb] == ["set", "failed"]           # logged once each
    assert orb[0]["side"] == "below" and float(orb[0]["level"]) == round(bars["h"].iloc[:15].max() * (1 - realtime.FAIL_BUF), 2)
    assert orb[1]["at_et"] == (bars.index[120] + dt.timedelta(minutes=1)).isoformat()


def test_fail_levels_cover_alerts_sent_before_a_restart(live, monkeypatch, tmp_path):
    import csv
    monkeypatch.setattr(realtime, "LEVELS_FILE", tmp_path / "lv.csv")
    bars = day_bars(breakout_at=40)
    monkeypatch.setattr(realtime, "fetch_today", lambda day: bars)
    for t in realtime.check_times(dt.date(2026, 11, 24))[:45]:
        realtime.run_once(t)
    (tmp_path / "lv.csv").unlink()
    realtime.STATE_FILE.unlink()                                    # a new run with an empty state
    realtime.run_once(realtime.check_times(dt.date(2026, 11, 24))[60])
    kinds = [r["kind"] for r in csv.DictReader((tmp_path / "lv.csv").open())]
    assert "Opening range breakout" in kinds


def test_market_line_sums_up_the_whole_market():
    line = realtime.market.market_line(realtime.market.changes(snaps()))
    assert line == "Biggest SPY stocks: 9 of 10 green · Chips +0.9% · Software +2.1% · 10 of 11 sectors up"


def test_alerts_carry_the_market_line(live, monkeypatch):
    bars = day_bars(breakout_at=40)
    monkeypatch.setattr(realtime, "fetch_today", lambda day: bars)
    realtime.run_once(T("2026-11-24 10:11:08"))
    e = [p for p in live if "embeds" in p and "Opening range breakout" in p["embeds"][0]["title"]][0]
    f = {x["name"]: x["value"] for x in e["embeds"][0]["fields"]}
    assert f["Market"].startswith("Biggest SPY stocks: 9 of 10 green")


def test_a_failing_market_snapshot_never_blocks_alerts(live, monkeypatch):
    bars = day_bars(breakout_at=40)
    monkeypatch.setattr(realtime, "fetch_today", lambda day: bars)
    monkeypatch.setattr(realtime.market, "fetch_snapshots", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("403")))
    realtime.run_once(T("2026-11-24 10:11:08"))
    e = [p for p in live if "embeds" in p and "Opening range breakout" in p["embeds"][0]["title"]]
    assert e and "Market" not in {x["name"] for x in e[0]["embeds"][0]["fields"]}


def test_silent_market_update_every_half_hour_with_changes_since_the_last(live, monkeypatch):
    bars = day_bars(breakout_at=40)
    monkeypatch.setattr(realtime, "fetch_today", lambda day: bars)
    for t in realtime.check_times(dt.date(2026, 11, 24)):
        if T("2026-11-24 10:29:00") < t < T("2026-11-24 10:31:00"):
            monkeypatch.setattr(realtime.market, "fetch_snapshots", lambda *a, **k: snaps(shift=0.4))
        realtime.run_once(t)
    ups = [p for p in live if "embeds" in p and p["embeds"][0]["title"].startswith("📊 Market check")]
    slots = [u["embeds"][0]["title"].split()[3] for u in ups]
    assert slots == [f"{h:02d}:{m:02d}" for h in range(10, 16) for m in (0, 30)]     # 10:00 ... 15:30, once each
    assert all(u.get("flags") == realtime.market.SILENT for u in ups)               # no phone ping
    first = {x["name"]: x["value"] for x in ups[0]["embeds"][0]["fields"]}
    second = {x["name"]: x["value"] for x in ups[1]["embeds"][0]["fields"]}
    assert "Since the last update" not in first and first["Overall"] == "Broad rally: 10 of 11 sectors up"
    assert second["Since the last update"].startswith("SPY +0.4% in the last half hour")
