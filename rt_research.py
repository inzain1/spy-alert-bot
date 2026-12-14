"""Backtest of rt_signals (the live real-time triggers) on Alpaca SPY 1-minute bars (2025 = design, 2026 = test).

Each trigger fires when a 1-minute bar closes (alert right after that bar).
Outcome: from the next bar's open, does price move +X% in the alert's direction before -X%
within 60 minutes (X = 0.2% and 0.3%)? Compared with a coin flip at the same minutes
(the same race, scored for both directions: coin = average of the two).
"""
from __future__ import annotations

import glob
import sys

import numpy as np
import pandas as pd

from rt_signals import DEFAULT, combine, triggers

ET = "America/New_York"
# Alpaca SIP SPY 1-minute bars, monthly parquet files (see .long-horizon/.../data/holdout_alpaca)
DATA_GLOB = ".long-horizon/spy-alert-bot-upgrade/data/holdout_alpaca/SPY_1m_*.parquet"


def load() -> pd.DataFrame:
    d = pd.concat(pd.read_parquet(f) for f in sorted(glob.glob(DATA_GLOB)))
    d["t"] = d["t"].dt.tz_convert(ET)
    d = d.set_index("t").sort_index()
    d = d.between_time("09:30", "15:59")
    d["day"] = d.index.date
    return d


def days(d):
    for day, g in d.groupby("day"):
        if len(g) < 300:          # skip half days / gaps
            continue
        yield day, g


def race(g, i, d, x, horizon=60):
    """+1 if +x% (in direction d) is touched before -x%, 0 if -x first, 0.5 if neither."""
    if i + 1 >= len(g):
        return np.nan
    entry = g["o"].iat[i + 1]
    up, dn = entry * (1 + x), entry * (1 - x)
    hh = g["h"].to_numpy()[i + 1:i + 1 + horizon]
    ll = g["l"].to_numpy()[i + 1:i + 1 + horizon]
    for a, b in zip(hh, ll):
        hit_up, hit_dn = a >= up, b <= dn
        if hit_up and hit_dn:
            return 0.5
        if hit_up:
            return 1.0 if d > 0 else 0.0
        if hit_dn:
            return 1.0 if d < 0 else 0.0
    return 0.5





def evaluate(d, p, years):
    rows = []
    prev = None
    for day, g in days(d):
        if day.year in years:
            for i, dr, k in combine(triggers(g, prev, p), p):
                r2, r3 = race(g, i, dr, 0.002), race(g, i, dr, 0.003)
                c2 = (race(g, i, 1, 0.002) + race(g, i, -1, 0.002)) / 2
                c3 = (race(g, i, 1, 0.003) + race(g, i, -1, 0.003)) / 2
                rows.append(dict(day=day, time=g.index[i].strftime("%H:%M"), kind=k, dir=dr,
                                 price=g["c"].iat[i], win2=r2, coin2=c2, win3=r3, coin3=c3))
        prev = dict(h=g["h"].max(), l=g["l"].min())
    return pd.DataFrame(rows)


def summary(r, ndays):
    def line(x):
        n = len(x)
        e2 = (x.win2 - x.coin2).mean() * 100
        se2 = (x.win2 - x.coin2).std(ddof=1) / np.sqrt(max(n, 1)) * 100
        return dict(n=n, per_day=round(n / ndays, 2), win2=round(x.win2.mean() * 100, 1),
                    coin2=round(x.coin2.mean() * 100, 1), edge2=round(e2, 1), se2=round(se2, 1),
                    win3=round(x.win3.mean() * 100, 1), coin3=round(x.coin3.mean() * 100, 1))
    out = {"ALL": line(r)}
    for k, x in r.groupby("kind"):
        out[k] = line(x)
    return pd.DataFrame(out).T


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1].startswith("--data="):
        DATA_GLOB = sys.argv.pop(1).split("=", 1)[1]
    d = load()
    nd = {y: sum(1 for day, g in days(d) if day.year == y) for y in (2025, 2026)}
    for y in (2025, 2026) if len(sys.argv) < 2 else [int(sys.argv[1])]:
        r = evaluate(d, DEFAULT, {y})
        print(f"\n=== {y} ({nd[y]} sessions) ===")
        print(summary(r, nd[y]).to_string())
        print("days with >=1 alert:", round(r.day.nunique() / nd[y] * 100, 1), "%")
