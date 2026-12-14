"""
Scores replayed alerts the way a 0DTE / short-dated SPY options trader would.

Entry: the open of the first price bar that starts at or after
  - "auto": the moment the alert was sent in the replay (the delay the live job
    really has: bar close + run/fetch latency + GitHub lateness), or
  - D minutes after the alert bar closed (entry delay D, e.g. 0/1/5/10).
With 1-minute path bars (--path-bars) that is to the minute; with 5-minute bars
only, it rounds UP to the next 5-minute bar (so delays 1-5 all enter at +5).

Per alert, in the alert's direction, from the entry price:
  r30 / r60 / rcl      move after 30 / 60 min and at the session close, in %
  mfe60 / mae60        best / worst excursion within 60 min, in %
  hit{x} / miss{x}     +x% reached before -x% by the CLOSE (a bar touching both = miss)
  h60_{x} / m60_{x}    the same, but the touch must come within 60 MINUTES
                       (fixed horizon: makes a 10:00 alert and a 15:30 alert comparable)
  coin*                the same race for a random direction at the same moment
                       (average of always-long and always-short): the baseline to beat
  opt60 / optcl        APPROXIMATE 0DTE option P&L: buy the at-the-money call (bullish)
                       or put (bearish) at entry, Black-Scholes, r=0, IV = prior-day
                       ^VIX close (a rough stand-in for 0DTE IV), expiring at the close;
                       exit after 60 min (model value) or hold to expiry (intrinsic),
                       minus a $0.02/share round-trip spread. In SPY dollars per share
                       (x100 per contract) and in % of the premium paid. An index CFD
                       (price > 2000) is treated as 10x SPY. Not a real option price.
Flags: closed (sent when NYSE was shut or about an older session), stale (sent more
than 10 min after its bar closed), repeat (same bar/kind/direction sent twice),
opposite (bullish and bearish on the same bar).
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

ET = "America/New_York"
THRESHOLDS = (0.2, 0.25, 0.3, 0.5)
BAR = pd.Timedelta(minutes=5)
SPREAD_RT = 0.02           # option round-trip spread, $ per SPY share
YEAR_MIN = 252 * 390       # trading minutes per year (vol time)

DESIGN = ("2011-01-01", "2021-12-31")
VALIDATE = ("2022-01-01", "2024-12-31")
HOLDOUT_START = "2025-01-02"


def period_of(d) -> str:
    d = pd.Timestamp(d)
    if d.tzinfo is not None:
        d = d.tz_convert(ET).tz_localize(None)
    if d >= pd.Timestamp(HOLDOUT_START):
        return "HOLDOUT (2025-01-02 on)"
    if d >= pd.Timestamp(VALIDATE[0]):
        return "VALIDATE (2022-2024)"
    if d >= pd.Timestamp(DESIGN[0]):
        return "DESIGN (2011-2021)"
    return "PRE-DESIGN (<2011)"


def _ncdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def bs(S, K, T_min, sigma, call: bool) -> float:
    """Black-Scholes, r = 0, T in trading minutes; intrinsic at/after expiry."""
    if T_min <= 0 or not sigma or sigma <= 0 or not np.isfinite(sigma):
        return max(0.0, S - K) if call else max(0.0, K - S)
    T = T_min / YEAR_MIN
    v = sigma * math.sqrt(T)
    d1 = (math.log(S / K) + 0.5 * v * v) / v
    d2 = d1 - v
    if call:
        return S * _ncdf(d1) - K * _ncdf(d2)
    return K * _ncdf(-d2) - S * _ncdf(-d1)


def _first(mask) -> float:
    i = np.flatnonzero(mask)
    return float(i[0]) if len(i) else np.inf


class Path:
    def __init__(self, bars: pd.DataFrame):
        bars = bars.sort_index()
        self.ns = bars.index.as_unit("ns").asi8
        self.o, self.h = bars["Open"].to_numpy(float), bars["High"].to_numpy(float)
        self.l, self.c = bars["Low"].to_numpy(float), bars["Close"].to_numpy(float)
        self.idx = bars.index
        dates = np.array(bars.index.date)
        self.last = pd.Series(np.arange(len(bars))).groupby(dates).transform("max").to_numpy()
        self.dates = dates
        step = pd.Series(bars.index[:2000]).diff().dt.total_seconds().div(60).dropna()
        self.step = int(step.mode().iloc[0]) if len(step) else 5


def score_alerts(bars: pd.DataFrame, alerts: pd.DataFrame, calendar, path_bars: pd.DataFrame | None = None,
                 entry_delay=None, vix: pd.DataFrame | None = None, path: Path | None = None) -> pd.DataFrame:
    """entry_delay: None = "auto" (the replay's send time), else minutes after the alert bar's close."""
    if alerts.empty:
        return alerts.copy()
    P = path or Path(path_bars if path_bars is not None else bars)
    vix_close = None
    if vix is not None and len(vix):
        vix_close = vix["Close"].copy()
        vix_close.index = pd.DatetimeIndex(vix_close.index).normalize()
        vix_close = vix_close.sort_index()
        vix_ns, vix_vals = vix_close.index.as_unit("ns").asi8, vix_close.to_numpy(float)
    a = alerts.copy()
    a["run_time"] = pd.to_datetime(a["run_time"], utc=True).dt.tz_convert(ET)
    a["bar_ts"] = pd.to_datetime(a["bar_ts"], utc=True).dt.tz_convert(ET)
    n60 = max(1, 60 // P.step)
    rows = []
    for r in a.itertuples(index=False):
        out = {}
        run_d = r.run_time.date()
        bounds = calendar.session_bounds(run_d)
        out["closed"] = bool(bounds is None or r.bar_ts.date() != run_d
                             or r.run_time < bounds[0] or r.bar_ts + BAR > bounds[1])
        out["stale"] = bool(r.run_time - (r.bar_ts + BAR) > pd.Timedelta(minutes=10))
        target = r.run_time if entry_delay is None else r.bar_ts + BAR + pd.Timedelta(minutes=float(entry_delay))
        j = int(np.searchsorted(P.ns, target.value, side="left"))
        if j >= len(P.ns) or P.dates[j] != r.bar_ts.date() or out["closed"]:
            rows.append(out)
            continue
        end = P.last[j]
        if end <= j:
            rows.append(out)
            continue
        s = 1 if r.direction == "bullish" else -1
        e = P.o[j]
        h, l, c = P.h[j:end + 1], P.l[j:end + 1], P.c[j:end + 1]
        out["entry_time"] = P.idx[j]
        out["entry"] = e
        out["entry_delay_min"] = (P.idx[j] - (r.bar_ts + BAR)).total_seconds() / 60
        for k in (30, 60):
            out[f"r{k}"] = 100 * s * (c[min(k // P.step, len(c)) - 1] / e - 1)
        out["rcl"] = 100 * s * (c[-1] / e - 1)
        w = min(n60, len(h))
        hi, lo = h[:w].max(), l[:w].min()
        out["mfe60"] = 100 * ((hi / e - 1) if s > 0 else (1 - lo / e))
        out["mae60"] = 100 * ((1 - lo / e) if s > 0 else (hi / e - 1))
        for x in THRESHOLDS:
            up = _first(h >= e * (1 + x / 100))
            dn = _first(l <= e * (1 - x / 100))
            fav, adv = (up, dn) if s > 0 else (dn, up)
            out[f"hit{x}"] = bool(fav < adv and np.isfinite(fav))
            out[f"miss{x}"] = bool(adv <= fav and np.isfinite(adv))
            out[f"coin{x}"] = 0.5 * ((up < dn and np.isfinite(up)) + (dn < up and np.isfinite(dn)))
            out[f"h60_{x}"] = bool(fav < adv and fav < n60)
            out[f"m60_{x}"] = bool(adv <= fav and adv < n60)
            out[f"coin60_{x}"] = 0.5 * ((up < dn and up < n60) + (dn < up and dn < n60))
        # approximate 0DTE ATM option
        sigma = np.nan
        if vix_close is not None:
            q = int(np.searchsorted(vix_ns, pd.Timestamp(r.bar_ts.date()).value, side="left"))
            if q > 0:
                sigma = float(vix_vals[q - 1]) / 100
        close_ts = bounds[1]
        t0 = (close_ts - P.idx[j]).total_seconds() / 60
        if np.isfinite(sigma) and t0 >= 10:
            scale = 10.0 if e > 2000 else 1.0
            prem0 = bs(e, e, t0, sigma, s > 0)
            k = min(n60, len(c)) - 1
            t1 = (close_ts - (P.idx[j + k] + pd.Timedelta(minutes=P.step))).total_seconds() / 60
            prem1 = bs(c[k], e, t1, sigma, s > 0)
            premc = max(0.0, s * (c[-1] - e))
            out["opt_prem"] = prem0 / scale
            out["opt60_usd"] = (prem1 - prem0) / scale - SPREAD_RT
            out["optcl_usd"] = (premc - prem0) / scale - SPREAD_RT / 2  # expiring: no exit spread
            out["opt60_ret"] = 100 * out["opt60_usd"] / (prem0 / scale) if prem0 > 0 else np.nan
        rows.append(out)
    sc = pd.concat([a.reset_index(drop=True), pd.DataFrame(rows, index=range(len(a)))], axis=1)
    sc["date"] = sc["run_time"].dt.date
    sc["period"] = sc["bar_ts"].map(period_of)
    sc["repeat"] = sc.duplicated(["bar_ts", "kind", "direction"], keep="first")
    sc["opposite"] = sc.groupby("bar_ts")["direction"].transform("nunique") > 1
    return sc


def _day_se(v: pd.Series, days: pd.Series) -> float:
    if len(v) < 3:
        return np.nan
    u = (v - v.mean()).groupby(days.values).sum()
    return float(np.sqrt((u ** 2).sum()) / len(v))


def summarize(s: pd.DataFrame, n_sessions: int) -> dict:
    out = {"alerts": int(len(s)), "sessions": int(n_sessions),
           "alerts_per_session": len(s) / n_sessions if n_sessions else np.nan,
           "days_with_alert": (s["date"].nunique() / n_sessions) if (n_sessions and len(s)) else 0.0}
    if s.empty:
        return out
    out["closed_mkt_alerts"] = int(s["closed"].sum())
    out["stale_alerts"] = int(s["stale"].sum())
    out["repeat_alerts"] = int(s["repeat"].sum())
    out["opposite_dir_bars"] = int(s.loc[s["opposite"], "bar_ts"].nunique())
    v = s[~s["closed"] & s.get("entry", pd.Series(np.nan, index=s.index)).notna()]
    out["scored"] = int(len(v))
    if v.empty:
        return out
    out["entry_delay_min"] = float(v["entry_delay_min"].mean())
    for c in ("r30", "r60", "rcl", "mfe60", "mae60"):
        out[c] = float(v[c].mean())
    for x in THRESHOLDS:
        for k in (f"hit{x}", f"miss{x}", f"coin{x}", f"h60_{x}", f"m60_{x}", f"coin60_{x}"):
            out[k] = float(v[k].astype(float).mean())
    edge = v["hit0.3"].astype(float) - v["coin0.3"]
    out["edge0.3"] = float(edge.mean())
    out["edge0.3_se"] = _day_se(edge, v["date"])
    e60 = v["h60_0.3"].astype(float) - v["coin60_0.3"]
    out["edge60_0.3"] = float(e60.mean())
    out["edge60_0.3_se"] = _day_se(e60, v["date"])
    out["false60_0.3"] = float(v["m60_0.3"].astype(float).mean())
    if "opt60_usd" in v and v["opt60_usd"].notna().any():
        o = v[v["opt60_usd"].notna()]
        out["opt_n"] = int(len(o))
        out["opt_prem"] = float(o["opt_prem"].mean())
        out["opt60_usd"] = float(o["opt60_usd"].mean())
        out["opt60_usd_se"] = _day_se(o["opt60_usd"], o["date"])
        out["opt60_ret_med"] = float(o["opt60_ret"].median())
        out["opt60_win"] = float((o["opt60_usd"] > 0).mean())
        out["optcl_usd"] = float(o["optcl_usd"].mean())
    return out


# ----------------------------------------------------------- paired -------
PAIRED_METRICS = {
    # name: (column, aggregation) ; "sum" = per-session total, "mean" = per-alert mean
    "alerts / session": (None, "count"),
    "false alerts / session (-0.3% first, 60 min)": ("m60_0.3", "sum"),
    "hit +0.3% first by close, per alert": ("hit0.3", "mean"),
    "edge vs coin (hit0.3 - coin0.3), per alert": ("edge0.3", "mean"),
    "60-min move %, per alert": ("r60", "mean"),
    "option P&L $/share at 60 min, per alert": ("opt60_usd", "mean"),
    "option P&L $/share at 60 min, per session (trade every alert)": ("opt60_usd", "sum"),
}


def _per_session(s: pd.DataFrame, sessions: list) -> dict:
    """{metric: (sum array, count array)} over `sessions` (zeros where no alert)."""
    s = s[~s["closed"] & s["entry"].notna()].copy() if len(s) and "entry" in s else s.iloc[0:0]
    if len(s):
        s["edge0.3"] = s["hit0.3"].astype(float) - s["coin0.3"]
    pos = {d: i for i, d in enumerate(sessions)}
    out = {}
    for name, (col, how) in PAIRED_METRICS.items():
        sm = np.zeros(len(sessions))
        ct = np.zeros(len(sessions))
        if len(s):
            x = s[s["date"].isin(pos)]
            if col is not None:
                x = x[x[col].notna()]
            g = x.groupby("date")
            n = g.size()
            ct[[pos[d] for d in n.index]] = n.to_numpy()
            if col is not None:
                sm_ = g[col].apply(lambda z: z.astype(float).sum())
                sm[[pos[d] for d in sm_.index]] = sm_.to_numpy()
        out[name] = (sm, ct, how)
    return out


def paired(cand: pd.DataFrame, base: pd.DataFrame, sessions: list, n_boot: int = 2000, seed: int = 0) -> list[dict]:
    """Candidate minus baseline on the same sessions; 95% CI by resampling sessions."""
    if not sessions:
        return []
    A, B = _per_session(cand, sessions), _per_session(base, sessions)
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(sessions), size=(n_boot, len(sessions)))
    rows = []
    for name in PAIRED_METRICS:
        (sa, ca, how), (sb, cb, _) = A[name], B[name]

        def stat(s_, c_, ix=None):
            if ix is not None:
                s_, c_ = s_[ix].sum(-1), c_[ix].sum(-1)
            else:
                s_, c_ = s_.sum(), c_.sum()
            n = len(sessions)
            if how == "count":
                return c_ / n
            if how == "sum":
                return s_ / n
            return np.where(c_ > 0, s_ / np.maximum(c_, 1), np.nan)

        pa, pb = stat(sa, ca), stat(sb, cb)
        ba, bb = stat(sa, ca, idx), stat(sb, cb, idx)
        d = ba - bb
        d = d[np.isfinite(d)]
        lo, hi = (np.percentile(d, 2.5), np.percentile(d, 97.5)) if len(d) > 20 else (np.nan, np.nan)
        rows.append({"metric": name, "cand_value": float(pa), "base_value": float(pb), "diff": float(pa - pb),
                     "ci_lo": float(lo), "ci_hi": float(hi), "n_cand": int(ca.sum()), "n_base": int(cb.sum())})
    return rows
