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


@pytest.fixture
def live(tmp_path, monkeypatch):
    monkeypatch.setenv("APCA_API_KEY_ID", "k")
    monkeypatch.setenv("APCA_API_SECRET_KEY", "s")
    monkeypatch.setattr(realtime, "STATE_FILE", tmp_path / "s.json")
    monkeypatch.setattr(realtime, "LOG_FILE", tmp_path / "l.csv")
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
    titles = [p["embeds"][0]["title"] for p in live]
    expected = rt_signals.combine(rt_signals.triggers(bars, {"h": 610.0, "l": 590.0}, rt_signals.DEFAULT),
                                  rt_signals.DEFAULT)
    assert len(titles) == len(expected) >= 1
    assert any("Bullish | Opening range breakout" in s for s in titles)
    assert len(set(titles)) == len(titles)


def test_first_post_comes_right_after_the_breakout_bar(live, monkeypatch):
    bars = day_bars(breakout_at=40)
    monkeypatch.setattr(realtime, "fetch_today", lambda day: bars)
    realtime.run_once(T("2026-11-24 10:10:08"))        # bar 39 closed, breakout bar 40 not yet
    assert not any("Opening range breakout" in p["embeds"][0]["title"] for p in live)
    realtime.run_once(T("2026-11-24 10:11:08"))        # bar 40 (10:10-10:11) has closed
    assert any("Opening range breakout" in p["embeds"][0]["title"] for p in live)


def test_missed_checks_do_not_post_stale_alerts(live, monkeypatch):
    bars = day_bars(breakout_at=40)
    monkeypatch.setattr(realtime, "fetch_today", lambda day: bars)
    realtime.run_once(T("2026-11-24 11:30:08"))        # first check 80 minutes after the breakout
    assert not any("Opening range breakout" in p["embeds"][0]["title"] for p in live)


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
