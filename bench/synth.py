"""Deterministic synthetic SPY-like 5m bars for tests (no network, no cache).

Random walk with trending stretches, an overnight gap, and a U-shaped volume
curve. Half days end at 13:00. `scenarios` overwrite chosen days with a designed
path so the v2 rules fire at known times:

    {"2026-11-23": {"drive": +0.012, "by": "10:00", "fail_at": "12:00", "fail_to": -0.006}}

  drive    move from the 09:30 open reached by the bar closing at `by` (and held)
  fail_at  from this bar-close time the price falls/rises to open x (1 + fail_to)
"""
from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd

ET = "America/New_York"


def _t(hhmm):
    h, m = (int(x) for x in hhmm.split(":"))
    return h * 60 + m - (9 * 60 + 30)  # minutes after the open


def make_bars(dates, seed: int = 0, start_price: float = 700.0, early_close=(), scenarios=None) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    scenarios = {pd.Timestamp(k).date(): v for k, v in (scenarios or {}).items()}
    price = start_price
    frames = []
    for d in dates:
        d = pd.Timestamp(d).date()
        close_t = dt.time(13, 0) if d in {pd.Timestamp(x).date() for x in early_close} else dt.time(16, 0)
        idx = pd.date_range(pd.Timestamp(dt.datetime.combine(d, dt.time(9, 30))).tz_localize(ET),
                            pd.Timestamp(dt.datetime.combine(d, close_t)).tz_localize(ET) - pd.Timedelta(minutes=5),
                            freq="5min")
        n = len(idx)
        price *= 1 + rng.normal(0, 0.003)  # overnight gap
        drift = np.repeat(rng.choice([-1, 1], size=n // 12 + 1) * 0.0005, 12)[:n]
        r = drift + rng.normal(0, 0.0009, n)
        closes = price * np.cumprod(1 + r)
        if d in scenarios:
            sc = scenarios[d]
            m_close = 5 * (np.arange(n) + 1)          # bar close, minutes after the open
            target = np.zeros(n)
            by = _t(sc.get("by", "10:00"))
            target = np.where(m_close <= by, sc.get("drive", 0.0) * m_close / by, sc.get("drive", 0.0))
            if sc.get("fail_at"):
                fa = _t(sc["fail_at"])
                k = (m_close - (fa - 30)) / 30.0       # 30-minute slide into the failure level
                slide = np.clip(k, 0, 1)
                target = np.where(m_close > fa - 30, target + slide * (sc["fail_to"] - sc.get("drive", 0.0)), target)
            closes = price * (1 + target + rng.normal(0, 0.0003, n))
        opens = np.r_[price, closes[:-1]]
        wick = np.abs(rng.normal(0, 0.0005, (2, n))) * closes
        highs = np.maximum(opens, closes) + wick[0]
        lows = np.minimum(opens, closes) - wick[1]
        u = np.linspace(-1, 1, n)
        vol = 4e5 * (1 + 2.5 * u ** 2) * rng.lognormal(0, 0.35, n)
        frames.append(pd.DataFrame({"Open": opens, "High": highs, "Low": lows, "Close": closes, "Volume": vol},
                                   index=idx))
        price = closes[-1]
    out = pd.concat(frames)
    out.index.name = "Datetime"
    return out


def make_daily(dates, level: float = 20.0, seed: int = 0) -> pd.DataFrame:
    """A daily series (e.g. ^VIX) with closes near `level` on each date."""
    rng = np.random.default_rng(seed)
    idx = pd.DatetimeIndex([pd.Timestamp(d) for d in dates])
    c = level + rng.normal(0, 0.3, len(idx))
    return pd.DataFrame({"Open": c, "High": c + 0.5, "Low": c - 0.5, "Close": c}, index=idx)


def run_times(day, start: str = "09:30", end: str = "15:55", delay_sec: int = 60) -> list[pd.Timestamp]:
    """Every 5-minute cron time between start and end (ET) on `day`, plus the run delay."""
    d = pd.Timestamp(day).strftime("%Y-%m-%d")
    times = pd.date_range(pd.Timestamp(f"{d} {start}", tz=ET), pd.Timestamp(f"{d} {end}", tz=ET), freq="5min")
    return [t + pd.Timedelta(seconds=delay_sec) for t in times]


def budget_times(day, start: str = "09:31", end: str = "15:51", delay_sec: int = 60) -> list[pd.Timestamp]:
    """Budget-mode cron runs: every 10 minutes at :x1 (ET), plus the run delay."""
    d = pd.Timestamp(day).strftime("%Y-%m-%d")
    times = pd.date_range(pd.Timestamp(f"{d} {start}", tz=ET), pd.Timestamp(f"{d} {end}", tz=ET), freq="10min")
    return [t + pd.Timedelta(seconds=delay_sec) for t in times]
