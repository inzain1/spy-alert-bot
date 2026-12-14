"""
PLAN.md section 5 must-fail cases, run against the bot's LIVE path (main.run_once)
through the replay harness (bench/sim.py): simulated clock, simulated yfinance,
fake Discord sender. Each case would fail on the old code; run
`pytest test_must_fail.py --code-dir .replay_cache/code/<main export>` to see it.

  (a) look-ahead: alerts must not change when the data after the alert time
      is removed; a deliberately leaky signal must be caught by that check.
  (b) no alert while the market is closed (weekend, NYSE holiday, after the
      close, after a half-day's 13:00 close, before the open).
  (c) no repeat alert for the same setup inside the cooldown across separate runs.
  (d) no alert from a failed, empty or stale fetch (and no crash).
"""
import pandas as pd
import pytest

import main
from bench.sim import Feed, Simulator
from bench.synth import make_bars, run_times

ET = "America/New_York"
DATES = [d for d in pd.bdate_range("2026-11-16", "2026-12-04") if d != pd.Timestamp("2026-11-26")]
HALF_DAY = "2026-11-27"


def T(s):
    return pd.Timestamp(s, tz=ET)


@pytest.fixture(scope="module")
def bars():
    return make_bars(DATES, seed=11, early_close=[HALF_DAY])


def replay(feed, times, sim_hook=None):
    with Simulator(main, feed) as sim:
        if sim_hook:
            sim_hook(sim)
        for t in times:
            sim.run(t)
    cols = ["run_time", "bar_ts", "kind", "direction", "price", "conviction", "zone_kind", "zone_level"]
    return pd.DataFrame(sim.rec.alerts, columns=cols + ["reasons"])[cols]


def in_subdir(tmp_path, monkeypatch, name):
    d = tmp_path / name
    d.mkdir()
    monkeypatch.chdir(d)


# ------------------------------------------------------- (a) look-ahead ---
def causal_mismatches(bars, times, cutoffs, tmp_path, monkeypatch, feed_cls=Feed, hook=None):
    """Replay with all data, then again with the data cut at each cutoff; return
    the alerts (sent up to the cutoff) that differ. Empty = no look-ahead."""
    in_subdir(tmp_path, monkeypatch, "full")
    full_feed = feed_cls(bars)
    full = replay(full_feed, times, hook and (lambda sim: hook(sim, full_feed)))
    bad = []
    for i, cut in enumerate(cutoffs):
        in_subdir(tmp_path, monkeypatch, f"cut{i}")
        cut_feed = feed_cls(bars[bars.index + pd.Timedelta(minutes=5) <= cut])  # only bars finished by `cut`
        part = replay(cut_feed, [t for t in times if t <= cut], hook and (lambda sim: hook(sim, cut_feed)))
        a = full[full.run_time <= cut].round({"price": 6, "zone_level": 6}).reset_index(drop=True)
        b = part.round({"price": 6, "zone_level": 6}).reset_index(drop=True)
        if not a.equals(b):
            bad.append((cut, len(a), len(b), pd.concat([a, b]).drop_duplicates(keep=False).head()))
    assert len(full[full.run_time <= min(cutoffs)]) > 0, "test data produced no alerts: check is vacuous"
    return bad


def test_a_replay_has_no_lookahead(bars, tmp_path, monkeypatch):
    times = run_times("2026-11-23") + run_times("2026-11-24")
    full_alerts_needed = [T("2026-11-23 11:31"), T("2026-11-23 15:21"), T("2026-11-24 10:46")]
    bad = causal_mismatches(bars, times, full_alerts_needed, tmp_path, monkeypatch)
    assert not bad, f"alerts depend on data after the alert time: {bad}"


def test_a_feed_never_serves_future_bars(bars):
    feed = Feed(bars)
    for now in [T("2026-11-23 09:30:00"), T("2026-11-23 09:31:00"), T("2026-11-23 12:34:56"),
                T("2026-11-23 15:59:59"), T("2026-11-26 11:00"), T("2026-11-27 14:00")]:
        w = feed.window(now, "5d", "5m")
        done = w.iloc[:-1]
        assert (done.index + pd.Timedelta(minutes=5) <= now).all()
        last = w.iloc[-1]
        if w.index[-1] + pd.Timedelta(minutes=5) > now:  # still forming: only its open is known
            assert last.High == last.Low == last.Close == last.Open
        assert w.index[-1] <= now
        assert len(set(w.index.date)) <= 5


def _leaky_hook(sim, feed):
    """Canary: a 'signal' that peeks 30 minutes ahead in the dataset the backtest
    was given (the classic backtest leak), and flips every alert to the
    direction the price is about to go."""
    real = main.detect_signals

    def leaky(df, zones):
        sigs = real(df, zones)
        ahead = feed.bars["Close"][feed.bars.index > df.index[-1]].iloc[5:6]
        for s in sigs:
            s.direction = "bullish" if (len(ahead) and ahead.iloc[0] > s.price) else "bearish"
        return sigs

    sim._patch(main, "detect_signals", leaky)


def test_a_leaky_signal_canary_is_caught(bars, tmp_path, monkeypatch):
    times = run_times("2026-11-23")
    bad = causal_mismatches(bars, times, [T("2026-11-23 11:31"), T("2026-11-23 13:01")],
                            tmp_path, monkeypatch, hook=_leaky_hook)
    assert bad, "the look-ahead check failed to catch a signal that reads future bars"


class _OffByOneFeed(Feed):
    """Canary: a data feed bug that serves the next bar early."""

    def window(self, now, period="5d", interval="5m"):
        return super().window(pd.Timestamp(now) + pd.Timedelta(minutes=5), period, interval)


def test_a_leaky_feed_canary_is_caught(bars, tmp_path, monkeypatch):
    times = run_times("2026-11-23")
    bad = causal_mismatches(bars, times, [T("2026-11-23 11:31"), T("2026-11-23 13:01")],
                            tmp_path, monkeypatch, feed_cls=_OffByOneFeed)
    assert bad, "the look-ahead check failed to catch a feed that serves future bars"


# --------------------------------------------- (b) market closed ----------
@pytest.fixture(scope="module")
def bars_bad_feed():
    """A feed that (wrongly) has a full 16:00 session on Thanksgiving and on the
    half day: the calendar alone must keep the bot quiet."""
    dates = sorted(DATES + [pd.Timestamp("2026-11-26")])
    return make_bars(dates, seed=11)


def test_b_control_open_session_alerts(bars):
    assert len(replay(Feed(bars), run_times("2026-11-25"))) > 0


def test_b_control_bad_feed_alerts_on_a_normal_day(bars_bad_feed):
    assert len(replay(Feed(bars_bad_feed), run_times("2026-11-25"))) > 0


@pytest.mark.parametrize("day,start,end", [
    ("2026-11-26", "08:00", "16:55"),   # Thanksgiving (NYSE holiday)
    ("2026-11-28", "08:00", "16:55"),   # Saturday
    ("2026-11-29", "08:00", "16:55"),   # Sunday
    ("2026-11-25", "16:00", "16:55"),   # after the close (first run is 16:01)
    ("2026-11-27", "13:00", "16:55"),   # after the 13:00 half-day close
    ("2026-11-25", "08:00", "09:25"),   # before the open
])
@pytest.mark.parametrize("feed_name", ["bars", "bars_bad_feed"])
def test_b_no_alert_when_market_closed(day, start, end, feed_name, request):
    feed = Feed(request.getfixturevalue(feed_name))
    alerts = replay(feed, run_times(day, start, end))
    assert alerts.empty, f"alerts sent while the market was closed:\n{alerts}"


# ------------------------------------- (d) failed / empty / stale fetch ---
STATE_FILES = ("state.json", "open_positions.json", "alerts_log.csv", "live_results_log.csv")


def _clear_state():
    import os
    for f in STATE_FILES:
        if os.path.exists(f):
            os.remove(f)


def first_alerting_run(bars, day="2026-11-24"):
    """Control: a run time at which a fresh bot DOES alert on healthy data."""
    with Simulator(main, Feed(bars)) as sim:
        for t in run_times(day, "10:30", "15:30"):
            _clear_state()
            if sim.run(t):
                _clear_state()
                return t
    pytest.fail("control failed: no alerting run found in the test data")


@pytest.mark.parametrize("mode", ["raise", "empty"])
def test_d_failed_or_empty_fetch_sends_nothing_and_does_not_crash(bars, mode):
    t0 = first_alerting_run(bars)
    feed = Feed(bars)
    feed.mode = mode
    assert replay(feed, [t0]).empty
    assert feed.calls >= 1


@pytest.mark.parametrize("lag", [pd.Timedelta(minutes=30), pd.Timedelta(hours=20)])
def test_d_stale_fetch_sends_nothing(bars, lag):
    t0 = first_alerting_run(bars)
    feed = Feed(bars)
    feed.data_cutoff = t0 - lag  # the feed stopped updating `lag` ago (20h: yesterday's bars)
    assert replay(feed, [t0]).empty


def test_d_frozen_feed_outage_does_not_repeat_alerts(bars):
    """Yahoo stops updating mid-session (as on 2026-11-05). Alerts may come from
    the last fresh bar once, never again from the frozen data."""
    t0 = first_alerting_run(bars)
    feed = Feed(bars)
    feed.data_cutoff = t0
    times = [t0 + pd.Timedelta(minutes=5 * k) for k in range(0, 18)]
    alerts = replay(feed, times)
    assert not alerts.empty, "control: the first run (fresh data) should alert"
    late = alerts[alerts.run_time > t0]
    assert late.empty, f"alerts sent from a frozen feed:\n{late}"


def test_d_first_run_of_the_day_ignores_yesterdays_bars(bars):
    """At 9:31 the only finished bars are yesterday's; nothing may fire from them."""
    for day in ["2026-11-17", "2026-11-18", "2026-11-19", "2026-11-20", "2026-11-23", "2026-11-24", "2026-11-25"]:
        _clear_state()
        assert replay(Feed(bars), run_times(day, "09:30", "09:30")).empty, day


# ------------------------------- (c) no repeat inside the cooldown --------
def test_c_no_repeat_inside_cooldown_across_runs(bars):
    """Two full sessions of scheduled runs; each run is a separate run_once()
    that reloads state from disk, as separate Actions jobs would."""
    import config
    from bench.sim import cooldown_violations
    times = run_times("2026-11-23") + run_times("2026-11-24")
    alerts = replay(Feed(bars), times)
    assert len(alerts) > 10, "control: the test data should produce alerts"
    bad = cooldown_violations(alerts, minutes=config.COOLDOWN_MINUTES, zone_tol=0.10)
    assert bad.empty, f"same setup re-alerted inside the {config.COOLDOWN_MINUTES}-min cooldown:\n{bad}"


def test_c_cooldown_survives_zone_level_drift(bars):
    """The same zone is re-derived every run and its level drifts by cents; the
    cooldown must still recognise it (old keys used the level rounded to 0.1)."""
    from indicators import Zone
    from signals import Signal
    levels = iter([700.00, 700.05, 700.10, 700.15])

    def fake_detect(df, zones):
        last = df.iloc[-1]
        zone = Zone(level=next(levels), kind="swing_low", touches=3)
        return [Signal(kind="bounce", direction="bullish", price=float(last["Close"]), zone=zone,
                       reasons=["fixture"], timestamp=last.name, conviction=5)]

    times = run_times("2026-11-24", "11:00", "11:15")  # 4 runs inside one 20-min cooldown
    alerts = replay(Feed(bars), times, lambda sim: sim._patch(main, "detect_signals", fake_detect))
    assert len(alerts) == 1, f"expected 1 alert for one drifting zone, got {len(alerts)}:\n{alerts}"


def test_c_state_saved_before_send(bars):
    """If the run dies right after posting, the next run must not re-send."""
    import json
    t0 = first_alerting_run(bars)

    def boom(signal):
        raise RuntimeError("process killed after the post")

    with pytest.raises(RuntimeError):
        with Simulator(main, Feed(bars)) as sim:
            sim._patch(main, "send_alert", boom)
            sim.run(t0)
    with open("state.json") as f:
        assert json.load(f)["last_alerts"], "nothing recorded before the send"
