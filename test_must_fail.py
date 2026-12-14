"""
PLAN.md section 5 must-fail cases for the v2 bot, run against its LIVE paths
through the replay harness (bench/sim.py): simulated clock, simulated yfinance
(SPY 5m + SPY daily + ^VIX daily, point-in-time), fake Discord sender. Every case
runs in BOTH run models: budget (main.run_once per 10-minute cron run) and fast
(main.run_day, one job per day).

  (a) look-ahead: alerts must not change when the data after the alert time is
      removed; a leaky rule and a leaky feed must be caught by that check.
  (b) no alert while the market is closed (holiday, weekend, after the close,
      after a half-day's 13:00 close, before the open), even from a feed that has
      bars for those times.
  (c) no repeat: tier-A rules once per session, no bar+direction twice, the daily cap
      and cooldown hold across separate runs/jobs; the alert is recorded before it is sent.
  (d) no alert from a failed, empty or stale fetch (5m bars, SPY daily, ^VIX
      daily), and none about a bar that closed too long ago.

Old v1 must-fail tests (run_once on the 5-minute cron): archive/v1_tests/.
"""
import json
import os

import pandas as pd
import pytest

import config
import main
import signals
from bench.sim import Feed, Simulator
from bench.synth import budget_times, make_bars, make_daily

ET = "America/New_York"
DATES = [d for d in pd.bdate_range("2026-10-01", "2026-12-04") if d != pd.Timestamp("2026-11-26")]
HALF_DAY = "2026-11-27"
SCEN = {
    "2026-11-23": {"drive": +0.012, "by": "10:00", "fail_at": "12:00", "fail_to": -0.006},  # OD bull 10:00 + failure
    "2026-11-24": {"drive": -0.012, "by": "10:30"},                                       # OD bear (10:00 or 10:30)
    "2026-11-25": {"drive": 0.0},                                                         # flat: nothing
    "2026-12-01": {"drive": +0.012, "by": "10:00"},                                       # OD bull, holds
    "2026-11-26": {"drive": +0.015, "by": "10:00", "fail_at": "12:00", "fail_to": -0.01},  # holiday (bad feed only)
    "2026-11-27": {"drive": -0.015, "by": "10:00", "fail_at": "13:30", "fail_to": +0.008},  # half day; the bad feed reverses after 13:00
    "2026-12-02": {"drive": +0.012, "by": "14:00"},   # slow trend day: tier B continuation at 14:30, no OD
}
MODES = ["budget", "fast"]


def T(s):
    return pd.Timestamp(s, tz=ET)


@pytest.fixture(scope="module")
def bars():
    return make_bars(DATES, seed=11, early_close=[HALF_DAY], scenarios=SCEN)


@pytest.fixture(scope="module")
def vix():
    return make_daily(pd.bdate_range("2026-09-01", "2026-12-31"), level=20.0)


def make_feed(bars, vix, cls=Feed):
    return cls(bars, daily={"^VIX": vix})


def run_days(feed, days, mode, hook=None, fast_start="09:45", budget_start="09:31", budget_end="15:51"):
    """Replay whole days in one run model; state persists across runs (cwd files)."""
    with Simulator(main, feed) as sim:
        if hook:
            hook(sim)
        for day in days:
            if mode == "fast":
                sim.run_day(T(f"{day} {fast_start}"), schedule="", latency_sec=2)
            else:
                for t in budget_times(day, budget_start, budget_end):
                    sim.run(t, latency_sec=2)
    cols = ["run_time", "bar_ts", "kind", "direction", "price"]
    a = pd.DataFrame(sim.rec.alerts, columns=cols + ["grade", "size_tier", "conviction", "zone_kind",
                                                         "zone_level", "reasons"])[cols]
    for c in ("run_time", "bar_ts"):
        a[c] = pd.to_datetime(a[c], utc=True).dt.tz_convert(ET)
    return a


def fresh(tmp_path, monkeypatch, name):
    d = tmp_path / name
    d.mkdir()
    monkeypatch.chdir(d)


# ------------------------------------------------------------- controls ----
@pytest.mark.parametrize("mode", MODES)
def test_control_rules_fire_where_designed(bars, vix, mode):
    a = run_days(make_feed(bars, vix), ["2026-11-23", "2026-11-24", "2026-11-25", "2026-12-01", "2026-12-02"], mode)
    got = {(str(r.bar_ts.date()), r.kind, r.direction) for r in a.itertuples()}
    assert ("2026-11-23", "opening_drive", "bullish") in got
    assert ("2026-11-23", "od_failure", "bearish") in got
    assert ("2026-11-24", "opening_drive", "bearish") in got
    assert ("2026-12-01", "opening_drive", "bullish") in got
    assert ("2026-12-02", "trend_continuation", "bullish") in got
    assert not any(d == "2026-11-25" for d, _, _ in got)
    od = a[(a.kind == "opening_drive") & (a.bar_ts.dt.date == pd.Timestamp("2026-11-23").date())]
    assert od.bar_ts.iloc[0].strftime("%H:%M") == "09:55"  # decided on the bar closing 10:00


# ------------------------------------------------------- (a) look-ahead ---
def causal_mismatches(bars, vix, days, mode, tmp_path, monkeypatch, feed_cls=Feed, hook=None):
    fresh(tmp_path, monkeypatch, f"full_{mode}")
    full_feed = make_feed(bars, vix, feed_cls)
    full = run_days(full_feed, days, mode, hook and (lambda sim: hook(sim, full_feed)))
    assert len(full) >= 2, "test data produced too few alerts: check is vacuous"
    bad = []
    for i, cut in enumerate(full.run_time):
        fresh(tmp_path, monkeypatch, f"cut{i}_{mode}")
        cut_feed = make_feed(bars[bars.index + pd.Timedelta(minutes=5) <= cut], vix, feed_cls)
        part = run_days(cut_feed, [d for d in days if pd.Timestamp(d).date() <= cut.date()], mode,
                        hook and (lambda sim: hook(sim, cut_feed)))
        a = full[full.run_time <= cut].round({"price": 6}).reset_index(drop=True)
        b = part[part.run_time <= cut].round({"price": 6}).reset_index(drop=True)
        if not a.equals(b):
            bad.append((cut, pd.concat([a, b]).drop_duplicates(keep=False).head()))
    return bad


@pytest.mark.parametrize("mode", MODES)
def test_a_no_lookahead(bars, vix, mode, tmp_path, monkeypatch):
    bad = causal_mismatches(bars, vix, ["2026-11-23", "2026-11-24", "2026-12-02"], mode, tmp_path, monkeypatch)
    assert not bad, f"alerts depend on data after the alert time: {bad}"


def test_a_feed_never_serves_future_bars(bars, vix):
    feed = make_feed(bars, vix)
    for now in [T("2026-11-23 09:30:00"), T("2026-11-23 10:00:03"), T("2026-11-23 12:34:56"),
                T("2026-11-23 15:59:59"), T("2026-11-27 14:00")]:
        w = feed.window(now, "5d", "5m")
        assert (w.iloc[:-1].index + pd.Timedelta(minutes=5) <= now).all()
        if w.index[-1] + pd.Timedelta(minutes=5) > now:
            last = w.iloc[-1]
            assert last.High == last.Low == last.Close == last.Open
        d = feed.daily_window("^VIX", now, "1mo")
        assert (d.index.date < now.date()).sum() == len(d) - (1 if d.index[-1].date() == now.date() else 0)


def _leaky_hook(sim, feed):
    """Canary: the opening-drive rule peeks at the price 30 minutes ahead in the
    replay's dataset and trades toward it."""
    real = signals.OpeningDrive.candidates

    def leaky(self, day):
        out = []
        for b, s in real(self, day):
            t = day.close_time(b)
            ahead = feed.bars["Close"][feed.bars.index >= t + pd.Timedelta(minutes=30)].iloc[:1]
            out.append((b, 1 if (len(ahead) and ahead.iloc[0] > day.C[b]) else -1))
        return out

    sim._patch(signals.OpeningDrive, "candidates", leaky)


@pytest.mark.parametrize("mode", MODES)
def test_a_leaky_rule_canary_is_caught(bars, vix, mode, tmp_path, monkeypatch):
    bad = causal_mismatches(bars, vix, ["2026-11-24", "2026-12-01"], mode, tmp_path, monkeypatch, hook=_leaky_hook)
    assert bad, "the look-ahead check failed to catch a rule that reads future bars"


class _NextBarEarlyFeed(Feed):
    """Canary: a feed bug that labels the NEXT bar's prices with the current bar's time."""

    def window(self, now, period="5d", interval="5m"):
        w = super().window(pd.Timestamp(now) + pd.Timedelta(minutes=5), period, interval)
        if interval == "5m":
            w = w.copy()
            w.index = w.index - pd.Timedelta(minutes=5)
        return w


@pytest.mark.parametrize("mode", MODES)
def test_a_leaky_feed_canary_is_caught(bars, vix, mode, tmp_path, monkeypatch):
    bad = causal_mismatches(bars, vix, ["2026-11-23", "2026-11-24"], mode, tmp_path, monkeypatch,
                            feed_cls=_NextBarEarlyFeed)
    assert bad, "the look-ahead check failed to catch a feed that serves future bars"


# --------------------------------------------- (b) market closed ----------
@pytest.fixture(scope="module")
def bars_bad_feed():
    """A feed that (wrongly) has a full session with an opening drive on
    Thanksgiving and on the half day after 13:00: the calendar must keep the bot quiet."""
    dates = sorted(DATES + [pd.Timestamp("2026-11-26")])
    return make_bars(dates, seed=11, scenarios=SCEN)


@pytest.mark.parametrize("mode", MODES)
def test_b_control_bad_feed_alerts_on_a_normal_day(bars_bad_feed, vix, mode):
    assert len(run_days(make_feed(bars_bad_feed, vix), ["2026-11-23"], mode)) > 0


@pytest.mark.parametrize("day,start,end", [
    ("2026-11-26", "08:01", "16:51"),   # Thanksgiving (NYSE holiday)
    ("2026-11-28", "08:01", "16:51"),   # Saturday
    ("2026-11-29", "08:01", "16:51"),   # Sunday
    ("2026-11-25", "16:01", "16:51"),   # after the close
    ("2026-11-27", "13:01", "16:51"),   # after the 13:00 half-day close
    ("2026-11-24", "08:01", "09:21"),   # before the open
])
@pytest.mark.parametrize("feed_name", ["bars", "bars_bad_feed"])
@pytest.mark.parametrize("mode", MODES)
def test_b_no_alert_when_market_closed(day, start, end, feed_name, mode, vix, request):
    feed = make_feed(request.getfixturevalue(feed_name), vix)
    if mode == "fast":
        a = run_days(feed, [day], mode, fast_start=start)
    else:
        a = run_days(feed, [day], mode, budget_start=start, budget_end=end)
    # a fast job started before the open legitimately waits for 10:00: only sends inside the closed window count
    a = a[(a.run_time >= T(f"{day} {start}")) & (a.run_time <= T(f"{day} {end}") + pd.Timedelta(minutes=10))]
    assert a.empty, f"alerts sent while the market was closed:\n{a}"


@pytest.mark.parametrize("mode", MODES)
def test_b_half_day_full_feed_quiet_after_1300(vix, mode):
    """The feed (wrongly) keeps trading after the 13:00 half-day close, and the opening drive
    fails at 13:30: the reversal must not be sent. Control: the 10:00 opening drive is."""
    full = make_bars(DATES, seed=11, scenarios=SCEN)  # no early close in the data
    v = vix[vix.index != pd.Timestamp("2026-11-26")]  # no VIX close on Thanksgiving, as in real data
    a = run_days(make_feed(full, v), [HALF_DAY], mode)
    assert (a.kind == "opening_drive").any(), "control: the morning alert should fire"
    assert (a.run_time < T(f"{HALF_DAY} 13:00")).all(), f"alert after the half-day close:\n{a}"

# ------------------------------------- (c) no repeat within the session ----
@pytest.mark.parametrize("mode", MODES)
def test_c_no_repeats_cap_and_cooldown(bars, vix, mode):
    """Tier-A rules at most once a session; never the same bar+direction twice; at most
    MAX_ALERTS_PER_DAY a day; COOLDOWN_MINUTES between alerts (od_failure exempt)."""
    a = run_days(make_feed(bars, vix), ["2026-11-23", "2026-11-24", "2026-12-01"], mode)
    assert len(a)
    per = a[a.kind.isin(["opening_drive", "od_failure"])].groupby([a.bar_ts.dt.date, "kind"]).size()
    assert (per == 1).all(), f"a tier-A rule alerted more than once in a session:\n{per}"
    assert not a.duplicated(["bar_ts", "direction"]).any(), a
    for d, g in a.groupby(a.bar_ts.dt.date):
        assert len(g) <= config.MAX_ALERTS_PER_DAY, g
        g = g.sort_values("bar_ts")
        gap = g.bar_ts.diff().dt.total_seconds() / 60
        assert ((gap.isna()) | (gap >= config.COOLDOWN_MINUTES) | (g.kind == "od_failure")).all(), g


def test_c_two_jobs_same_day_do_not_repeat(bars, vix, monkeypatch):
    """A manual run plus the scheduled one, or both run models on one day: state is shared."""
    monkeypatch.setattr(config, "ROUND_STEP", 2.5)   # scenario written for $2.50 levels (2 alerts that day)
    feed = make_feed(bars, vix)
    with Simulator(main, feed) as sim:
        sim.run_day(T("2026-11-23 09:45"), latency_sec=2)
        sim.run_day(T("2026-11-23 09:50"), latency_sec=2)
        for t in budget_times("2026-11-23"):
            sim.run(t, latency_sec=2)
    a = pd.DataFrame(sim.rec.alerts)
    assert len(a) == 2 and set(a.kind) == {"opening_drive", "od_failure"}, a


@pytest.mark.parametrize("mode", MODES)
def test_c_state_saved_before_send(bars, vix, mode):
    def boom(alert):
        raise RuntimeError("process killed after the post")

    with pytest.raises(RuntimeError):
        with Simulator(main, make_feed(bars, vix)) as sim:
            sim._patch(main, "send_alert", boom)
            if mode == "fast":
                sim.run_day(T("2026-11-23 09:45"))
            else:
                for t in budget_times("2026-11-23"):
                    sim.run(t)
    with open(config.STATE_FILE) as f:
        assert any(x["kind"] == "opening_drive" for x in json.load(f)["sent"]), "nothing recorded before the send"
    # the restarted job must not send it again
    a = run_days(make_feed(bars, vix), ["2026-11-23"], mode)
    assert "opening_drive" not in set(a.kind)


# ------------------------------------- (d) failed / empty / stale fetch ---
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("fail", ["raise", "empty"])
def test_d_failed_or_empty_fetch_sends_nothing_and_does_not_crash(bars, vix, mode, fail):
    feed = make_feed(bars, vix)
    feed.mode = fail
    assert run_days(feed, ["2026-11-23"], mode).empty
    assert feed.calls >= 1


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("cutoff", ["2026-11-23 09:50", "2026-11-22 16:00", "2026-11-20 15:00"])
def test_d_stale_feed_sends_nothing(bars, vix, mode, cutoff):
    """The feed stopped updating (before the 10:00 bar / over the weekend / before
    Friday's close: the SPY daily bars are stale too)."""
    feed = make_feed(bars, vix)
    feed.data_cutoff = T(cutoff)
    assert run_days(feed, ["2026-11-23"], mode).empty


@pytest.mark.parametrize("mode", MODES)
def test_d_stale_vix_sends_nothing(bars, vix, mode):
    v = vix[vix.index != pd.Timestamp("2026-11-20")]  # the prior session's VIX close is missing
    assert run_days(make_feed(bars, v), ["2026-11-23"], mode).empty
    assert len(run_days(make_feed(bars, vix), ["2026-11-23"], mode)) > 0  # control


@pytest.mark.parametrize("mode", MODES)
def test_d_low_vix_gate(bars, mode, monkeypatch):
    """Prior VIX <= 15: no tier A/B alert (only FYI tier C, and none with tier C off)."""
    low = make_daily(pd.bdate_range("2026-09-01", "2026-12-31"), level=13.0)
    a = run_days(make_feed(bars, low), ["2026-11-23", "2026-12-01"], mode)
    assert len(a) and set(a.kind) <= {r.name for r in signals.active_rules() if r.tier == "C"}, a
    monkeypatch.setattr(config, "TIER_C_ENABLED", False)
    assert run_days(make_feed(bars, low), ["2026-11-23", "2026-12-01"], mode).empty


def test_d_vix_uses_prior_close_not_todays_row(bars, vix):
    """yfinance's daily ^VIX includes a still-forming row for today; it must be ignored."""
    v = vix.copy()
    v.loc[pd.Timestamp("2026-11-23"), ["Open", "High", "Low", "Close"]] = 99.0
    feed = make_feed(bars, v)
    feed.now = T("2026-11-23 10:00:05")
    import yfinance
    real = yfinance.download
    yfinance.download = feed.yf_download
    try:
        import data
        ctx = data.fetch_context(T("2026-11-23 10:00:05"))
    finally:
        yfinance.download = real
    assert ctx.vix_prev == pytest.approx(float(vix.loc["2026-11-20", "Close"]))
    assert ctx.prev_day == pd.Timestamp("2026-11-20").date()


@pytest.mark.parametrize("mode", MODES)
def test_d_never_alerts_about_an_old_bar(bars, vix, mode):
    """Late starts (GitHub lateness): an alert must be sent within
    MAX_ALERT_DELAY_MINUTES of its bar's close, else skipped."""
    late = pd.Timedelta(minutes=config.MAX_ALERT_DELAY_MINUTES)
    feed = make_feed(bars, vix)
    if mode == "fast":
        a = run_days(feed, ["2026-11-23", "2026-12-01"], mode, fast_start="10:12")
    else:
        a = run_days(feed, ["2026-11-23", "2026-12-01"], mode, budget_start="10:12", budget_end="10:12")
    assert not ((a.kind == "opening_drive") & (a.bar_ts.dt.strftime("%H:%M") == "09:55")).any(), a
    assert ((a.run_time - (a.bar_ts + pd.Timedelta(minutes=5))) <= late).all(), a


@pytest.mark.parametrize("mode", MODES)
def test_d_frozen_feed_mid_session(bars, vix, mode):
    """Yahoo stops updating at 11:00 (as on 2026-11-05): nothing after that may
    be decided on frozen data."""
    feed = make_feed(bars, vix)
    feed.data_cutoff = T("2026-11-23 11:00")
    a = run_days(feed, ["2026-11-23"], mode)
    assert (a.kind == "opening_drive").any(), "control: the 10:00 alert comes from fresh data"
    assert (a.bar_ts < T("2026-11-23 11:00")).all(), a


@pytest.mark.parametrize("mode", MODES)
def test_d_stale_spy_daily_sends_nothing(bars, vix, mode):
    """Yahoo's SPY daily lacks the prior session: ATR14% would be a day old -> no alerts."""
    from bench.bars import daily_from_bars
    spy = daily_from_bars(bars)
    spy = spy[spy.index != pd.Timestamp("2026-11-20")]
    feed = Feed(bars, daily={"^VIX": vix, "SPY": spy})
    assert run_days(feed, ["2026-11-23"], mode).empty
    assert len(run_days(Feed(bars, daily={"^VIX": vix, "SPY": daily_from_bars(bars)}), ["2026-11-23"], mode)) > 0


@pytest.mark.parametrize("mode", MODES)
def test_d_missing_opening_bar_sends_nothing(bars, vix, mode):
    """Without today's 09:30 bar the 'open' would be wrong: no alerts."""
    b = bars[bars.index != T("2026-11-23 09:30")]
    assert run_days(make_feed(b, vix), ["2026-11-23"], mode).empty


def test_d_completed_bars_only(bars, vix, monkeypatch):
    """fetch_today must drop the still-forming bar Yahoo also returns."""
    import data
    feed = make_feed(bars, vix)
    feed.now = T("2026-11-23 10:02:30")
    monkeypatch.setattr("yfinance.download", feed.yf_download)
    b = data.fetch_today(feed.now)
    assert b.index[-1] == T("2026-11-23 09:55")


def test_d_gated_day_fast_job_exits_without_watching(bars, monkeypatch):
    """VIX <= 15 with tier C off: no rule can fire, so the fast job must end right
    after the daily context (saves Actions minutes) and never poll intraday bars."""
    monkeypatch.setattr(config, "TIER_C_ENABLED", False)
    low = make_daily(pd.bdate_range("2026-09-01", "2026-12-31"), level=13.0)
    feed = make_feed(bars, low)
    with Simulator(main, feed) as sim:
        sim.run_day(T("2026-11-23 09:45"))
    assert feed.calls == 2, feed.calls  # SPY daily + ^VIX daily only
