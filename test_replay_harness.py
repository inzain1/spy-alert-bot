"""Unit tests for the replay harness plumbing (bench/) and the NYSE calendar."""
import datetime as dt
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import market_calendar as mc
from bench.score import score_alerts, summarize
from bench.sim import Feed, cron_times, schedule, workflow_crons
from bench.synth import make_bars

ET = "America/New_York"
REPO = Path(__file__).resolve().parent


def test_cron_expansion_matches_github_schedule():
    t = cron_times(["*/5 13-20 * * 1-5"], "2026-11-23", "2026-11-29")  # Mon..Sun
    days = pd.Series([x.date() for x in t]).value_counts()
    assert len(days) == 5 and (days == 96).all()
    assert t[0] == pd.Timestamp("2026-11-23 13:00", tz="UTC") and t[-1] == pd.Timestamp("2026-11-27 20:55", tz="UTC")


def test_schedule_converts_to_et_with_delay_and_dst():
    winter = schedule(["0 20 * * 1-5"], "2026-12-07", "2026-12-07", delay_sec=60)
    summer = schedule(["0 20 * * 1-5"], "2026-07-07", "2026-07-07", delay_sec=60)
    assert str(winter[0]) == "2026-12-07 15:01:00-05:00"
    assert str(summer[0]) == "2026-07-07 16:01:00-04:00"


def test_workflow_cron_is_read_from_the_code_version():
    for wf in ("spy_bot.yml", "spy_bot_fast.yml"):
        crons = workflow_crons(REPO / ".github" / "workflows" / wf)
        assert crons and all(len(c.split()) == 5 for c in crons)


def test_bars_cut_at_half_day_close_and_resampled_from_1m():
    from bench.bars import normalise
    idx = pd.date_range("2026-11-27 09:00", "2026-11-27 17:00", freq="1min", tz=ET)
    idx = idx.append(pd.date_range("2026-11-30 09:00", "2026-11-30 17:00", freq="1min", tz=ET))
    raw = pd.DataFrame({"open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5, "volume": 10}, index=idx)
    raw.index = raw.index.tz_convert("UTC")
    df = normalise(raw.reset_index().rename(columns={"index": "timestamp"}))
    half = df[df.index.date == dt.date(2026, 11, 27)]
    full = df[df.index.date == dt.date(2026, 11, 30)]
    assert half.index[-1].strftime("%H:%M") == "12:55" and full.index[-1].strftime("%H:%M") == "15:55"
    assert full.index[0].strftime("%H:%M") == "09:30" and len(full) == 78
    assert full["Volume"].iloc[0] == 50                            # 5 one-minute bars summed


def test_loop_schedule_chain_gaps_and_drops():
    import gate
    from bench.sim import loop_schedule, old_loop_check_times
    base = loop_schedule(gate.check_times, "2026-07-06", "2026-07-12")          # Mon..Sun
    assert len(base) == 5 * 134 and {t.second for t, _ in base} == {20, 50}
    gap = loop_schedule(gate.check_times, "2026-07-06", "2026-07-12", restart_gap_sec=300)
    lost = sorted({t for t, _ in base} - {t for t, _ in gap})
    # summer: kick 13:17 UTC + 60 s = 09:18 ET, run of 340 min ends 14:58 ET, 5 minutes lost
    assert len(lost) == 5 * 2 and lost[0].strftime("%H:%M:%S") == "15:00:20", lost[:2]
    win = loop_schedule(gate.check_times, "2026-12-07", "2026-12-07", restart_gap_sec=300)
    assert {t.strftime("%H:%M:%S") for t, _ in base[:0]} == set() and len(win) == 134 - 2   # 13:58 ET hand-over
    jit = loop_schedule(gate.check_times, "2026-07-06", "2026-07-06", jitter_sec=10, drop_frac=0.1, seed=1)
    assert 100 < len(jit) < 134 and all(20 <= t.second < 30 or 50 <= t.second < 60 for t, _ in jit)
    old = loop_schedule(old_loop_check_times, "2026-07-06", "2026-07-06")
    assert old[0][0].strftime("%H:%M:%S") == "09:30:10" and len(old) == 79


def test_config_strings_with_env():
    import replay
    assert replay.parse_configs(["a=main:persist", "b=WORKTREE:persist:fast",
                                 "c=WORKTREE:persist:budget@TIER_C_ENABLED=false,X=1"]) == [
        ("a", "main", "persist", "budget", {}), ("b", "WORKTREE", "persist", "fast", {}),
        ("c", "WORKTREE", "persist", "budget", {"TIER_C_ENABLED": "false", "X": "1"})]


def test_feed_matches_yfinance_shape_and_resamples():
    bars = make_bars(pd.bdate_range("2026-11-16", "2026-11-20"), seed=1)
    feed = Feed(bars)
    feed.now = pd.Timestamp("2026-11-20 10:16", tz=ET)
    raw = feed.yf_download("SPY", interval="5m", period="5d")
    assert isinstance(raw.columns, pd.MultiIndex) and raw.index.tz is not None
    assert raw.index[-1] == pd.Timestamp("2026-11-20 10:15", tz=ET)  # forming bar present, like Yahoo
    m15 = feed.window(feed.now, "5d", "15m")
    assert m15.index[-1] == pd.Timestamp("2026-11-20 10:15", tz=ET)
    assert (m15.index.minute % 15 == 0).all()
    daily = feed.window(feed.now, "5d", "1d")
    assert len(daily) == 5


def test_scoring_moves_race_and_delays():
    idx = pd.date_range("2026-11-20 09:30", periods=78, freq="5min", tz=ET)
    close = np.r_[100.0, np.linspace(100.05, 103, 77)]
    bars = pd.DataFrame({"Open": np.r_[100.0, close[:-1]], "High": close + 0.01, "Low": close - 0.01,
                         "Close": close, "Volume": 1.0}, index=idx)
    alerts = pd.DataFrame([{"run_time": idx[1] + pd.Timedelta(seconds=30), "bar_ts": idx[0], "kind": "opening_drive",
                            "direction": "bullish", "price": 100.0}])
    vix = pd.DataFrame({"Close": [20.0]}, index=pd.DatetimeIndex(["2026-11-19"]))
    s = score_alerts(bars, alerts, mc, vix=vix)                    # auto: next 5m bar after the send time
    assert s.loc[0, "entry_time"] == idx[2] and s.loc[0, "entry"] == close[1]
    assert s.loc[0, "hit0.3"] and not s.loc[0, "miss0.3"] and s.loc[0, "coin0.3"] == 0.5
    assert s.loc[0, "h60_0.3"]                                     # +0.3% within 60 min
    assert s.loc[0, "r30"] == pytest.approx(100 * (close[1 + 6] / close[1] - 1))
    assert s.loc[0, "opt60_usd"] > 0 and s.loc[0, "opt_prem"] > 0
    s0 = score_alerts(bars, alerts, mc, entry_delay=0, vix=vix)    # entry at the alert bar's close
    assert s0.loc[0, "entry_time"] == idx[1]
    m = summarize(s, 1)
    assert m["coin0.3"] == pytest.approx(0.5) and m["edge0.3"] == pytest.approx(0.5)


def test_bs_option_proxy_sane():
    from bench.score import bs
    c = bs(600, 600, 390, 0.16, True)            # 1 trading day, 16% vol: ~ 0.4 * S * sigma * sqrt(1/252)
    assert c == pytest.approx(0.4 * 600 * 0.16 / np.sqrt(252), rel=0.05)
    assert bs(600, 600, 390, 0.16, False) == pytest.approx(c)
    assert bs(605, 600, 0, 0.16, True) == 5 and bs(605, 600, 0, 0.16, False) == 0


def test_paired_bootstrap_identical_is_zero():
    from bench.score import paired
    days = [pd.Timestamp(d).date() for d in ("2026-11-02", "2026-11-03", "2026-11-04")]
    s = pd.DataFrame({"date": days, "closed": False, "entry": 1.0, "hit0.3": [True, False, True],
                      "coin0.3": 0.5, "m60_0.3": [False, True, False], "r60": [0.1, -0.2, 0.3],
                      "opt60_usd": [0.5, -0.4, 0.2]})
    for r in paired(s, s.copy(), days):
        assert r["diff"] == 0 and r["ci_lo"] == 0 and r["ci_hi"] == 0


def test_periods_pinned_by_date():
    from bench.score import period_of
    assert period_of("2021-12-31").startswith("DESIGN") and period_of("2022-01-03").startswith("VALIDATE")
    assert period_of("2024-12-31").startswith("VALIDATE") and period_of("2025-01-02").startswith("HOLDOUT")


def test_feed_serves_daily_point_in_time():
    bars = make_bars(pd.bdate_range("2026-10-01", "2026-11-20"), seed=1)
    vix = pd.DataFrame({"Open": 20.0, "High": 21.0, "Low": 19.0, "Close": np.arange(37.0)},
                       index=pd.bdate_range("2026-10-01", "2026-11-20"))
    feed = Feed(bars, daily={"^VIX": vix})
    feed.now = pd.Timestamp("2026-11-20 10:16", tz=ET)
    v = feed.yf_download("^VIX", interval="1d", period="1mo")
    assert v.index[-2].date() == pd.Timestamp("2026-11-19").date()
    assert v[("Close", "^VIX")].iloc[-1] == 20.0               # today's row: only its open is known
    spy = feed.yf_download("SPY", interval="1d", period="1mo")
    assert spy.index[-1].date() == pd.Timestamp("2026-11-20").date()
    assert feed.yf_download("QQQ", interval="1d", period="1mo").empty

@pytest.mark.parametrize("day,expected", [
    ("2026-11-26", None),                    # Thanksgiving
    ("2026-12-25", None),                    # Christmas
    ("2026-07-03", None),                    # Independence Day observed (Jul 4 = Sat)
    ("2026-04-03", None),                    # Good Friday
    ("2027-01-01", None), ("2027-03-26", None), ("2027-06-18", None), ("2027-07-05", None),
    ("2027-12-24", None),                    # Christmas observed (Dec 25 = Sat)
    ("2025-01-09", None),                    # national day of mourning
    ("2026-11-28", None),                    # Saturday
    ("2026-11-27", "13:00"), ("2026-12-24", "13:00"), ("2025-07-03", "13:00"), ("2027-11-26", "13:00"),
    ("2026-11-25", "16:00"), ("2027-12-23", "16:00"), ("2022-12-30", "16:00"),
])
def test_nyse_calendar(day, expected):
    b = mc.session_bounds(dt.date.fromisoformat(day))
    if expected is None:
        assert b is None
    else:
        assert b[0].strftime("%H:%M") == "09:30" and b[1].strftime("%H:%M") == expected


def test_calendar_is_open():
    assert mc.is_open(pd.Timestamp("2026-11-25 15:59", tz=ET))
    assert not mc.is_open(pd.Timestamp("2026-11-25 16:00:30", tz=ET))
    assert not mc.is_open(pd.Timestamp("2026-11-27 13:05", tz=ET))
    assert not mc.is_open(pd.Timestamp("2026-11-26 11:00", tz=ET))
    assert not mc.is_open(pd.Timestamp("2026-11-25 09:29", tz=ET))
