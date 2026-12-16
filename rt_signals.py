"""Real-time SPY triggers on 1-minute bars: the same code runs live (realtime.py) and in the
backtest (rt_research.py).

A trigger fires when a 1-minute bar closes, the way chart-alert tools do it: an opening
range break, a break of yesterday's high/low, a VWAP reclaim/loss, a volume surge or a
fast 5-minute move. These describe a move as it happens. Tested on Alpaca SPY 1-minute
bars (2025 design, 2026 untouched test): about 3.6 alerts a day, and the move continued
+0.2% before reversing -0.2% about 51-52% of the time (a coin flip is 50%).
"""
from __future__ import annotations

import numpy as np
import pandas as pd

DEFAULT = dict(or_min=15, buf=0.0005, last_min=380, vwap_min_start=30, vwap_hold=15,
               vol_x=3.0, vol_body=0.0008, burst=0.0025, cap=10, cooldown=10,
               exh_look=10, exh_fade=0.7, exh_gap=30,
               from_open=(0.005, 0.01), dayx_start=30, dayx_age=20, dayx_gap=30)


def triggers(g: pd.DataFrame, prev: pd.Series | None, p: dict) -> list[tuple[int, int, str]]:
    """List of (bar index i, direction +1/-1, kind) for one session. Bar i closes -> alert."""
    o, h, l, c, v = (g[k].to_numpy() for k in "ohlcv")
    n = len(g)
    tp = (h + l + c) / 3
    vwap = np.cumsum(tp * v) / np.maximum(np.cumsum(v), 1)
    out = []
    fired = set()
    hi, lo = np.maximum.accumulate(h), np.minimum.accumulate(l)
    k = p.get("exh_look", 10)
    exh_hi = exh_lo = -10_000
    nl_last = nh_last = -10_000
    orn = p["or_min"]
    orh, orl = h[:orn].max(), l[:orn].min()
    buf = p["buf"]
    for i in range(1, n):
        mins = i  # minutes since 9:30
        if mins > p["last_min"]:
            break
        # opening range break
        if i >= orn:
            if c[i] > orh * (1 + buf) and "orb+" not in fired:
                out.append((i, 1, "Opening range breakout")); fired.add("orb+")
            if c[i] < orl * (1 - buf) and "orb-" not in fired:
                out.append((i, -1, "Opening range breakdown")); fired.add("orb-")
        # prior-day high / low
        if prev is not None:
            if c[i] > prev["h"] * (1 + buf) and c[i - 1] <= prev["h"] * (1 + buf) and "pdh" not in fired:
                out.append((i, 1, "Broke above yesterday's high")); fired.add("pdh")
            if c[i] < prev["l"] * (1 - buf) and c[i - 1] >= prev["l"] * (1 - buf) and "pdl" not in fired:
                out.append((i, -1, "Broke below yesterday's low")); fired.add("pdl")
        # VWAP reclaim / loss after being on the other side for a while
        if i >= p["vwap_min_start"]:
            side = np.sign(c[i - p["vwap_hold"]:i] - vwap[i - p["vwap_hold"]:i])
            if (side < 0).all() and c[i] > vwap[i] * (1 + buf):
                out.append((i, 1, "Reclaimed VWAP"))
            if (side > 0).all() and c[i] < vwap[i] * (1 - buf):
                out.append((i, -1, "Lost VWAP"))
        # volume surge with a strong bar
        if i >= 20:
            av = v[i - 20:i].mean()
            body = (c[i] - o[i]) / o[i]
            if v[i] >= p["vol_x"] * av and abs(body) >= p["vol_body"]:
                out.append((i, int(np.sign(body)), "Volume surge"))
        # exhaustion: a new high (low) of the day in the last k minutes, volume fading below
        # exh_fade x the 20 minutes before, then the first bar closing below (above) the two
        # previous bars' lows (highs) -> alert in the reversal direction
        if "exh_look" in p and i >= max(30, k + 21):
            base = v[i - k - 20:i - k].mean()
            fade = v[i - k:i].mean() < p["exh_fade"] * base
            if fade and hi[i - 1] > hi[i - k - 1] and c[i] < l[i - 2:i].min() and i - exh_hi > p["exh_gap"]:
                out.append((i, -1, "Exhaustion at the high")); exh_hi = i
            if fade and lo[i - 1] < lo[i - k - 1] and c[i] > h[i - 2:i].max() and i - exh_lo > p["exh_gap"]:
                out.append((i, 1, "Exhaustion at the low")); exh_lo = i
        # how far SPY is from today's open: once per level and direction (0.5%, 1%)
        for lvl in p.get("from_open", ()):
            ch = c[i] / o[0] - 1
            if ch <= -lvl and f"open-{lvl}" not in fired:
                out.append((i, -1, f"Down {lvl * 100:g}% from open")); fired.add(f"open-{lvl}")
            if ch >= lvl and f"open+{lvl}" not in fired:
                out.append((i, 1, f"Up {lvl * 100:g}% from open")); fired.add(f"open+{lvl}")
        # a new low (high) of the day, when the old one held for dayx_age minutes first
        if "dayx_start" in p and i >= p["dayx_start"]:
            age_lo = i - 1 - int(np.argmin(l[:i]))
            age_hi = i - 1 - int(np.argmax(h[:i]))
            if c[i] < lo[i - 1] and age_lo >= p["dayx_age"] and i - nl_last >= p["dayx_gap"]:
                out.append((i, -1, "New low of the day")); nl_last = i
            if c[i] > hi[i - 1] and age_hi >= p["dayx_age"] and i - nh_last >= p["dayx_gap"]:
                out.append((i, 1, "New high of the day")); nh_last = i
        # 5-minute momentum burst
        if i >= 5:
            r5 = c[i] / c[i - 5] - 1
            r5p = c[i - 1] / c[i - 6] - 1 if i >= 6 else 0
            if abs(r5) >= p["burst"] and abs(r5p) < p["burst"]:
                out.append((i, int(np.sign(r5)), "Fast move"))
    return out


def combine(tr, p):
    """Cooldown per direction and a daily cap; earliest first."""
    tr = sorted(tr)
    keep, last = [], {}
    for i, d, k in tr:
        if len(keep) >= p["cap"]:
            break
        if d in last and i - last[d] < p["cooldown"]:
            continue
        keep.append((i, d, k)); last[d] = i
    return keep


def resolve(g: pd.DataFrame, i: int, d: int, x: float = 0.002, horizon: int = 60, final: bool = True):
    """Score an alert at bar i in direction d (the live score and the backtest use this):
    from the next bar's open, 1.0 if price moves +x in the alert's direction before -x,
    0.0 if -x comes first, 0.5 if both in one bar or neither within `horizon` bars.
    With final=False it returns None while it is still undecided (fewer than `horizon`
    bars after the alert and neither level touched); final=True scores the bars there are."""
    if i + 1 >= len(g):
        return None if not final else np.nan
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
    if len(hh) < horizon and not final:
        return None
    return 0.5

