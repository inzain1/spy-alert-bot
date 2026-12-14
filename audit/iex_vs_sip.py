"""Audit: how much do Alpaca's free IEX 1-minute bars differ from full-market (SIP) bars,
and do the live triggers (rt_signals) fire the same way on both? Read-only: fetches
historical bars, prints a summary. Never posts anywhere."""
import datetime as dt
import os
import sys
import time

import numpy as np
import pandas as pd
import requests

sys.path.insert(0, os.getcwd())
import market_calendar  # noqa: E402
import rt_signals  # noqa: E402

ET = "America/New_York"
H = {"APCA-API-KEY-ID": os.environ["APCA_API_KEY_ID"], "APCA-API-SECRET-KEY": os.environ["APCA_API_SECRET_KEY"]}
URL = "https://data.alpaca.markets/v2/stocks/SPY/bars"
START, END = os.environ.get("AUDIT_START", "2026-09-01"), os.environ.get("AUDIT_END", "2026-12-12")


def bars(feed, tf, start, end):
    rows, params = [], {"timeframe": tf, "start": start, "end": end, "feed": feed, "limit": 10000,
                        "adjustment": "raw", "sort": "asc"}
    while True:
        for attempt in range(5):
            r = requests.get(URL, headers=H, params=params, timeout=60)
            if r.status_code in (429,) or r.status_code >= 500:
                time.sleep(3 * (attempt + 1)); continue
            break
        r.raise_for_status()
        j = r.json(); rows += j.get("bars") or []
        if not j.get("next_page_token"):
            break
        params["page_token"] = j["next_page_token"]
    df = pd.DataFrame(rows)
    df["t"] = pd.to_datetime(df.t, utc=True).dt.tz_convert(ET)
    return df.set_index("t").sort_index()[["o", "h", "l", "c", "v"]]


def session(df, day):
    s = pd.Timestamp(dt.datetime.combine(day, dt.time(9, 30)), tz=ET)
    e = pd.Timestamp(dt.datetime.combine(day, dt.time(16, 0)), tz=ET)
    g = df[(df.index >= s) & (df.index < e)]
    if g.empty:
        return g
    grid = pd.date_range(s, g.index[-1], freq="1min")      # same gap filling as realtime.fetch_today
    g = g.reindex(grid)
    g["c"] = g["c"].ffill()
    for k in ("o", "h", "l"):
        g[k] = g[k].fillna(g["c"])
    g["v"] = g["v"].fillna(0)
    return g.dropna()


iex = bars("iex", "1Min", START, END)
sip = bars("sip", "1Min", START, END)
daily = bars("sip", "1Day", "2026-08-01", END)
print(f"fetched IEX {len(iex)} and SIP {len(sip)} 1-minute bars, {START}..{END}")

days = [d for d in sorted(set(sip.index.date)) if market_calendar.is_trading_day(d)
        and not market_calendar.is_early_close(d)]
bp, vol_share, missing, rows = [], [], [], []
P = rt_signals.DEFAULT
for day in days:
    gs, gi = session(sip, day), session(iex, day)
    if len(gs) < 380 or len(gi) < 300:
        continue
    raw_i = iex[(iex.index >= gs.index[0]) & (iex.index <= gs.index[-1])]
    missing.append(1 - len(raw_i) / len(gs))
    j = gs.index.intersection(gi.index)
    bp.append(((gi.loc[j, "c"] - gs.loc[j, "c"]).abs() / gs.loc[j, "c"] * 1e4).to_numpy())
    vol_share.append(gi["v"].sum() / gs["v"].sum())
    pd_ = daily[daily.index.date < day]
    prev = {"h": float(pd_["h"].iloc[-1]), "l": float(pd_["l"].iloc[-1])} if len(pd_) else None
    ts = rt_signals.combine(rt_signals.triggers(gs, prev, P), P)
    ti = rt_signals.combine(rt_signals.triggers(gi, prev, P), P)
    for src, lst, other in (("sip", ts, ti), ("iex", ti, ts)):
        for i, d, k in lst:
            match = [x for x in other if x[2] == k and x[1] == d and abs(x[0] - i) <= 2]
            win = rt_signals.resolve(gs, i, d, final=True)        # always scored on full-market bars
            rows.append(dict(day=day, src=src, kind=k, i=i, matched=bool(match),
                             lag=(match[0][0] - i) if match else np.nan, win=win))

bp = np.concatenate(bp)
r = pd.DataFrame(rows)
n = len([1 for _ in vol_share])
print(f"\nsessions compared: {n}")
print(f"IEX share of SPY volume: median {np.median(vol_share) * 100:.1f}%")
print(f"IEX minutes with no trade (filled flat): median {np.median(missing) * 100:.2f}% of the session")
print(f"close difference IEX vs SIP: median {np.median(bp):.2f} bp, 95th pct {np.percentile(bp, 95):.2f} bp, "
      f"max {bp.max():.1f} bp")
s, i_ = r[r.src == "sip"], r[r.src == "iex"]
print(f"\nalerts per day: SIP {len(s) / n:.2f}, IEX {len(i_) / n:.2f}")
print(f"SIP alerts also fired on IEX (same trigger and direction within 2 min): {s.matched.mean() * 100:.0f}%")
print(f"IEX alerts that SIP also fired: {i_.matched.mean() * 100:.0f}%")
print(f"hit rate (scored on SIP bars): SIP alerts {s.win.mean() * 100:.1f}%, IEX alerts {i_.win.mean() * 100:.1f}%")
print("\nby trigger (share of SIP alerts also on IEX / alerts per day SIP, IEX):")
for k in sorted(r.kind.unique()):
    a, b = s[s.kind == k], i_[i_.kind == k]
    print(f"  {k:30s} {a.matched.mean() * 100 if len(a) else float('nan'):5.0f}%   {len(a) / n:.2f}  {len(b) / n:.2f}")
