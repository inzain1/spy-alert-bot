"""
Simulation primitives that let the bot's LIVE code path (main.run_once) run
against history as if it were a real scheduled run:

  Feed        serves bars exactly as yfinance would at a given moment: only
              bars that have started by `now`, the still-forming bar reduced
              to information known at `now` (O=H=L=C=its open, volume
              pro-rated from the previous bar), the last N sessions for a
              period like "5d", resampled for other minute/day intervals.
  cron_times  expands the workflow's cron lines (UTC) into run times.
  Simulator   patches yfinance.download -> Feed, the wall clock -> the
              simulated run time (time-machine), main.send_alert/send_result
              -> a recorder, and requests.post -> an exception (so nothing can
              ever reach Discord). Then `run(now)` calls main.run_once().

Nothing here imports bot modules; the caller passes the imported `main`.
"""
from __future__ import annotations

import contextlib
import io
import re
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

ET = "America/New_York"


# ---------------------------------------------------------------- feed ----
def _parse_period_sessions(period: str | None) -> int | None:
    if not period or period == "max":
        return None
    m = re.fullmatch(r"(\d+)(d|wk|mo|y)", period)
    if not m:
        raise ValueError(f"unsupported period {period!r}")
    n, unit = int(m.group(1)), m.group(2)
    return n * {"d": 1, "wk": 5, "mo": 21, "y": 252}[unit]


def _interval_minutes(interval: str) -> int | None:
    if interval.endswith("m"):
        return int(interval[:-1])
    if interval.endswith("h"):
        return 60 * int(interval[:-1])
    if interval in ("1d",):
        return None
    raise ValueError(f"unsupported interval {interval!r}")


class Feed:
    """Point-in-time view of a bar history (tz-aware ET index, OHLCV)."""

    def __init__(self, bars: pd.DataFrame, base_minutes: int = 5, daily: dict | None = None,
                 symbol: str = "SPY"):
        """`daily`: optional {ticker: daily OHLC DataFrame} served for interval="1d"
        (e.g. "^VIX", or "SPY" to use real daily bars instead of ones rebuilt from
        the intraday bars). Rows are served point-in-time: only dates before
        `now`'s date, plus a still-forming row for today (the base symbol's from
        today's intraday bars so far; other tickers: today's open only)."""
        bars = bars[["Open", "High", "Low", "Close", "Volume"]].astype(float).sort_index()
        self.bars = bars
        self.symbol = symbol
        self.daily = {}
        for k, v in (daily or {}).items():
            v = v.copy()
            idx = pd.DatetimeIndex(v.index)
            idx = idx.tz_convert(ET).tz_localize(None) if idx.tz is not None else idx
            v.index = idx.normalize()
            if "Volume" not in v.columns:
                v["Volume"] = 0.0
            self.daily[k] = v[["Open", "High", "Low", "Close", "Volume"]].astype(float).sort_index()
        # seconds each download takes on the simulated clock (set by Simulator)
        self.latency_sec = 0.0
        self.advance = None
        self.base = pd.Timedelta(minutes=base_minutes)
        self._ns = bars.index.as_unit("ns").asi8
        dates = np.array(bars.index.date)
        change = np.r_[True, dates[1:] != dates[:-1]]
        self._sess_start = np.flatnonzero(change)
        self.now: pd.Timestamp | None = None
        # failure injection for tests: None | "raise" | "empty"
        self.mode: str | None = None
        # if set, data stops at this time even though the clock moves on (stale feed)
        self.data_cutoff: pd.Timestamp | None = None
        self.calls = 0

    def window(self, now, period: str | None = "5d", interval: str = "5m") -> pd.DataFrame:
        now = pd.Timestamp(now).tz_convert(ET)
        data_now = now if self.data_cutoff is None else min(now, pd.Timestamp(self.data_cutoff).tz_convert(ET))
        end = int(np.searchsorted(self._ns, data_now.value, side="right"))
        if end == 0:
            return self.bars.iloc[:0].copy()
        n_sess = _parse_period_sessions(period)
        start = 0
        if n_sess is not None:
            s = int(np.searchsorted(self._sess_start, end - 1, side="right")) - 1
            start = int(self._sess_start[max(0, s - n_sess + 1)])
        w = self.bars.iloc[start:end].copy()
        last_open = w.index[-1]
        if last_open + self.base > data_now:
            # Forming bar: only what is known at `data_now`.
            o = w["Open"].iloc[-1]
            frac = (data_now - last_open) / self.base
            prev_vol = w["Volume"].iloc[-2] if len(w) > 1 else 0.0
            w.iloc[-1] = [o, o, o, o, float(prev_vol) * frac]
        return self._resample(w, interval)

    def daily_window(self, ticker: str, now, period: str | None = "1mo") -> pd.DataFrame:
        now = pd.Timestamp(now).tz_convert(ET)
        data_now = now if self.data_cutoff is None else min(now, pd.Timestamp(self.data_cutoff).tz_convert(ET))
        d = self.daily[ticker]
        today = pd.Timestamp(data_now.date())
        prior = d[d.index < today]
        n = _parse_period_sessions(period)
        if n is not None:
            prior = prior.iloc[-n:]
        out = prior
        if ticker == self.symbol:
            w = self.window(data_now, period="1d", interval="1d")
            if len(w) and w.index[-1].date() == data_now.date():
                row = w.iloc[[-1]].copy()
                row.index = pd.DatetimeIndex([today])
                out = pd.concat([prior, row])
        elif today in d.index and data_now.time() >= pd.Timestamp("09:30").time():
            o = float(d.loc[today, "Open"])
            out = pd.concat([prior, pd.DataFrame({"Open": [o], "High": [o], "Low": [o], "Close": [o],
                                                  "Volume": [0.0]}, index=pd.DatetimeIndex([today]))])
        out = out.copy()
        out.index = pd.DatetimeIndex([pd.Timestamp(x).tz_localize(ET) for x in out.index])
        return out

    def _resample(self, w: pd.DataFrame, interval: str) -> pd.DataFrame:
        minutes = _interval_minutes(interval)
        if minutes is not None and pd.Timedelta(minutes=minutes) == self.base:
            return w
        agg = {"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"}
        if minutes is None:  # daily
            out = w.groupby(w.index.date).agg(agg)
            out.index = pd.DatetimeIndex([pd.Timestamp(d).tz_localize(ET) for d in out.index])
            return out
        if pd.Timedelta(minutes=minutes) < self.base:
            raise ValueError(f"feed base is {self.base}, cannot serve {interval}")
        out = w.resample(f"{minutes}min", label="left", closed="left", origin="start_day", offset="30min").agg(agg)
        return out.dropna(subset=["Close"])

    def yf_download(self, tickers=None, *args, interval: str = "1d", period: str | None = None, **kwargs):
        """Drop-in replacement for yfinance.download (single ticker)."""
        self.calls += 1
        if self.advance is not None and self.latency_sec:
            self.advance(self.latency_sec)
        if self.mode == "raise":
            raise ConnectionError("simulated yfinance failure")
        if self.mode == "empty":
            return pd.DataFrame()
        now = self.now if self.now is not None else pd.Timestamp.now(tz=ET)
        ticker = tickers if isinstance(tickers, str) else self.symbol
        if interval == "1d" and ticker in self.daily:
            w = self.daily_window(ticker, now, period or "1mo")
        elif ticker != self.symbol:
            return pd.DataFrame()  # a ticker this feed has no data for
        else:
            w = self.window(now, period=period or "1mo", interval=interval)
        if w.empty:
            return pd.DataFrame()
        out = pd.DataFrame({
            "Adj Close": w["Close"], "Close": w["Close"], "High": w["High"],
            "Low": w["Low"], "Open": w["Open"], "Volume": w["Volume"],
        })
        out.columns = pd.MultiIndex.from_tuples([(c, ticker) for c in out.columns], names=["Price", "Ticker"])
        out.index.name = "Datetime"
        return out


# --------------------------------------------------------------- cron -----
def _cron_field(spec: str, lo: int, hi: int) -> list[int]:
    vals: set[int] = set()
    for part in spec.split(","):
        step = 1
        if "/" in part:
            part, step_s = part.split("/")
            step = int(step_s)
        if part == "*":
            a, b = lo, hi
        elif "-" in part:
            a, b = (int(x) for x in part.split("-"))
        else:
            a = b = int(part)
        vals.update(range(a, b + 1, step))
    return sorted(vals)


def cron_times(crons: list[str], start_date, end_date) -> list[pd.Timestamp]:
    """All UTC fire times of the cron lines between two dates (inclusive, UTC dates).
    Minute/hour/month/day-of-week fields are interpreted (day-of-month must be '*',
    which keeps cron's OR rule for dom+dow out of play)."""
    out: set[pd.Timestamp] = set()
    days = pd.date_range(pd.Timestamp(start_date), pd.Timestamp(end_date), freq="D")
    for expr in crons:
        minute, hour, dom, month, dow = expr.split()
        if dom != "*":
            raise ValueError(f"only '*' day-of-month supported: {expr}")
        mins, hours = _cron_field(minute, 0, 59), _cron_field(hour, 0, 23)
        months = set(_cron_field(month, 1, 12))
        dows = {d % 7 for d in _cron_field(dow, 0, 7)}  # 0/7 = Sunday
        for day in days:
            if (day.weekday() + 1) % 7 not in dows or day.month not in months:
                continue
            for h in hours:
                for m in mins:
                    out.add(pd.Timestamp(day.year, day.month, day.day, h, m, tz="UTC"))
    return sorted(out)


def workflow_crons(workflow_path) -> list[str]:
    with open(workflow_path, encoding="utf-8") as f:
        return re.findall(r"cron:\s*[\"']([^\"']+)[\"']", f.read())


def schedule(crons, start_date, end_date, delay_sec: float = 60, jitter_sec: float = 0,
             drop_frac: float = 0, seed: int = 0) -> list[pd.Timestamp]:
    """Simulated run start times (ET): cron fire time + startup delay (+ optional
    random lateness / dropped runs, as GitHub's scheduler does)."""
    return [t for t, _ in schedule_pairs(crons, start_date, end_date, delay_sec, jitter_sec, drop_frac, seed)]


def schedule_pairs(crons, start_date, end_date, delay_sec: float = 60, jitter_sec: float = 0,
                   drop_frac: float = 0, seed: int = 0) -> list[tuple[pd.Timestamp, str]]:
    """Like schedule(), but each start time comes with the cron line that fired it."""
    rng = np.random.default_rng(seed)
    fires = sorted((t, c) for c in crons for t in cron_times([c], start_date, end_date))
    out = []
    for t, c in fires:
        if drop_frac and rng.random() < drop_frac:
            continue
        d = delay_sec + (rng.uniform(0, jitter_sec) if jitter_sec else 0)
        out.append(((t + pd.Timedelta(seconds=d)).tz_convert(ET), c))
    return sorted(out)


def loop_schedule(check_times_fn, start_date, end_date, delay_sec: float = 0, jitter_sec: float = 0,
                  drop_frac: float = 0, restart_gap_sec: float = 0, seed: int = 0, run_minutes: float = 340,
                  kick_utc: str = "13:17", startup_sec: float = 60) -> list[tuple[pd.Timestamp, str]]:
    """Check times of the self-restarting LOOP workflow (spy_bot.yml), as (ET time, "loop").

    check_times_fn(date) -> the ET check times the bot's loop would use that day (new bot:
    gate.check_times; old bot on origin/main: every 5-minute boundary + 10 s).
    Chain model: on each weekday the backup kick starts a run at kick_utc + startup_sec; each
    run lives run_minutes, then the next run starts restart_gap_sec later (GitHub queueing,
    the one-checker guard, checkout and pip). Checks that fall in a gap are lost. Each check
    is late by delay_sec + uniform(0, jitter_sec) (process start, sleep granularity), and a
    share drop_frac of checks is dropped at random (a failed check)."""
    rng = np.random.default_rng(seed)
    out = []
    for day in pd.date_range(pd.Timestamp(start_date), pd.Timestamp(end_date), freq="D"):
        if day.weekday() >= 5:
            continue
        h, m = (int(x) for x in kick_utc.split(":"))
        s = pd.Timestamp(day.year, day.month, day.day, h, m, tz="UTC") + pd.Timedelta(seconds=startup_sec)
        windows = []
        for _ in range(6):
            e = s + pd.Timedelta(minutes=run_minutes)
            windows.append((s, e))
            s = e + pd.Timedelta(seconds=restart_gap_sec)
        for t in check_times_fn(day.date()):
            t = pd.Timestamp(t).tz_convert(ET)
            if drop_frac and rng.random() < drop_frac:
                continue
            t = t + pd.Timedelta(seconds=delay_sec + (rng.uniform(0, jitter_sec) if jitter_sec else 0))
            if any(a <= t < b for a, b in windows):
                out.append((t, "loop"))
    return sorted(out)


def old_loop_check_times(day) -> list[pd.Timestamp]:
    """The old bot's loop on origin/main: `python main.py` at every 5-minute boundary + 10 s, all
    day (its main.py skips outside market hours); only the 09:30-16:00 ET part matters."""
    d = pd.Timestamp(day)
    return list(pd.date_range(f"{d.date()} 09:30:10", f"{d.date()} 16:00:10", freq="5min", tz=ET))


# ---------------------------------------------------------- simulator -----
@dataclass
class Recorder:
    alerts: list[dict] = field(default_factory=list)
    results: list[dict] = field(default_factory=list)
    now: pd.Timestamp | None = None
    live_clock: bool = True  # stamp alerts with the (simulated) clock at send time

    def alert(self, signal) -> bool:
        zone = getattr(signal, "zone", None)
        self.alerts.append({
            "run_time": pd.Timestamp.now(tz=ET) if self.live_clock else self.now,
            "grade": getattr(signal, "grade", ""),
            "size_tier": getattr(signal, "size_tier", getattr(signal, "tier", "")),
            "bar_ts": pd.Timestamp(signal.timestamp),
            "kind": signal.kind,
            "direction": signal.direction,
            "price": float(signal.price),
            "conviction": int(getattr(signal, "conviction", 0) or 0),
            "zone_kind": getattr(zone, "kind", "") if zone is not None else "",
            "zone_level": float(zone.level) if zone is not None else np.nan,
            "reasons": " | ".join(getattr(signal, "reasons", []) or []),
        })
        return True

    def result(self, outcome: dict) -> bool:
        self.results.append({"run_time": self.now, **{k: outcome.get(k) for k in
                             ("kind", "direction", "entry_time", "result", "resolved_at")}})
        return True


def _forbid_network(*args, **kwargs):
    raise RuntimeError("network call blocked by replay harness (no Discord posts allowed)")


class Simulator:
    """Runs `main_module.run_once()` at simulated times against `feed`.
    Use as a context manager so patches are always removed."""

    def __init__(self, main_module, feed: Feed, log_stream=None):
        self.main = main_module
        self.feed = feed
        self.rec = Recorder()
        self.log = log_stream if log_stream is not None else io.StringIO()
        self._saved: list[tuple[object, str, object]] = []

    def _patch(self, obj, name, value):
        self._saved.append((obj, name, getattr(obj, name)))
        setattr(obj, name, value)

    def __enter__(self):
        import requests
        import yfinance
        self._patch(yfinance, "download", self.feed.yf_download)
        self._patch(requests, "post", _forbid_network)
        self._patch(requests, "get", _forbid_network)
        self._patch(self.main, "send_alert", self.rec.alert)
        if hasattr(self.main, "send_result"):
            self._patch(self.main, "send_result", self.rec.result)
        return self

    def __exit__(self, *exc):
        for obj, name, value in reversed(self._saved):
            setattr(obj, name, value)
        self._saved.clear()
        return False

    def run(self, now, latency_sec: float = 0.0) -> list[dict]:
        """One cron-style run: main.run_once() (the old bot, and the new bot's
        budget mode) with the clock frozen at `now`, except that each yfinance
        download takes `latency_sec` of simulated time."""
        import time_machine
        now = pd.Timestamp(now).tz_convert(ET)
        self.rec.now = now
        n0 = len(self.rec.alerts)
        with time_machine.travel(now.to_pydatetime(), tick=False) as tm, contextlib.redirect_stdout(self.log):
            self._clock(tm, latency_sec)
            print(f"--- run @ {now}")
            self.main.run_once()
        self.feed.advance = None
        return self.rec.alerts[n0:]

    def run_day(self, start, schedule: str = "", latency_sec: float = 0.0) -> list[dict]:
        """One fast-mode daily job: main.run_day() started at `start`; its sleeps
        move the simulated clock instead of waiting."""
        import time_machine
        start = pd.Timestamp(start).tz_convert(ET)
        self.rec.now = start
        n0 = len(self.rec.alerts)
        with time_machine.travel(start.to_pydatetime(), tick=False) as tm, contextlib.redirect_stdout(self.log):
            self._clock(tm, latency_sec)
            print(f"--- job @ {start} (cron {schedule!r})")
            self.main.run_day(sleep_fn=lambda s: self._shift(tm, s), schedule=schedule)
        self.feed.advance = None
        return self.rec.alerts[n0:]

    def _clock(self, tm, latency_sec):
        self.feed.now = None  # the feed follows the travelled clock
        self.feed.latency_sec = latency_sec
        self.feed.advance = lambda s: self._shift(tm, s)

    @staticmethod
    def _shift(tm, seconds):
        if seconds > 0:
            tm.shift(pd.Timedelta(seconds=float(seconds)).to_pytimedelta())


def cooldown_violations(alerts: pd.DataFrame, minutes: float = 20, zone_tol: float = 0.35,
                        atr: float | None = None) -> pd.DataFrame:
    """Alerts that repeat an earlier alert of the same kind+direction (and the
    same zone, within `zone_tol` dollars, or both zone-less) less than
    `minutes` after it was SENT. Used by tests and the report."""
    if alerts.empty:
        return alerts
    a = alerts.sort_values("run_time").reset_index(drop=True)
    bad = []
    for i, r in a.iterrows():
        prior = a.iloc[:i]
        prior = prior[(prior.kind == r.kind) & (prior.direction == r.direction)
                      & (r.run_time - prior.run_time < pd.Timedelta(minutes=minutes))]
        if prior.empty:
            continue
        if np.isnan(r.zone_level):
            same = prior.zone_level.isna()
        else:
            same = (prior.zone_level - r.zone_level).abs() <= zone_tol
        if same.any():
            bad.append(i)
    return a.loc[bad]
