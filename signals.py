"""
Alert rules (v2, the pre-registered tiered set from research rounds R1-R3; see
.long-horizon/spy-alert-bot-upgrade/research/r3/SIGNALS_R3.md). Do not tune these
on 2025+ data: that period is the holdout that judges them.

How rules work (pluggable: config.SIGNALS lists the active ones by name):
  A rule is a class with `name`, `tier` ("A"/"B"/"C") and
      candidates(day) -> list of (bar index b, direction +1/-1)
  where `day` (DayBars) holds today's 5-minute bars that have CLOSED by the decision
  time plus daily values known before the open. A candidate at bar b may use only
  bars 0..b, so recomputing from scratch on every run is causal and gives the same
  answer as the research code. The live job takes the candidates at the bar it is
  deciding on and passes them through `combine()`.

Rule families A/B/C are internal tags (combine priority), NOT strength: in the one-shot
2025-26 holdout (real SPY) none had a direction edge over a coin flip at the same minute
(A -2.4, B -4.8, C -2.3 points). The alert's strength mark is the ATR14 move-size tier.
Tier A (pre-2025 research had it above a coin flip; refuted out of sample):
  opening_drive  bar closing 10:00, else 10:30: |close/open - 1| >= 0.35 x ATR14%
                 -> with the move; prior VIX close > 15; once a day.
  od_failure     after an opening-drive candidate: first close through the bar
                 closing 14:00 that is back through the open by 0.15 x ATR14% x open
                 -> the other way; once a day; exempt from the cooldown.
Tier B:
  trend_continuation  VIX > 15; bars closing 11:00, 11:30, ..., 14:30: move from
                 the open >= 0.5 ATR and close in the outer quarter of the day's
                 range -> with the move; not if it repeats today's opening drive.
Tier C (config.TIER_C_ENABLED):
  trend_cont_lowvix, od_lowvix, pullback, pm_break, pdhl_reclaim, round_level, ib_fade.
Combination (combine): at one bar the higher tier wins; skip if MAX_ALERTS_PER_DAY (8) alerts were sent
today, if the same bar+direction was sent, if < COOLDOWN_MINUTES (15) since the last alert (except
od_failure), or if the bar closes after 15:30.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

import config

ET = "America/New_York"
BAR = pd.Timedelta(minutes=5)
TIER_RANK = {"A": 0, "B": 1, "C": 2}
TIER_LABEL = {"A": "family A", "B": "family B", "C": "family C"}   # internal tags, not strength


def bar_of(m: int) -> int:
    """Index of the 5-minute bar that closes m minutes after 09:30."""
    return m // 5 - 1


def minutes(hhmm: str) -> int:
    h, m = (int(x) for x in hhmm.split(":"))
    return h * 60 + m - (9 * 60 + 30)


class DayBars:
    """Today's closed 5m bars as arrays + the daily context, with research-style helpers."""

    def __init__(self, bars: pd.DataFrame, ctx):
        self.bars = bars
        self.ctx = ctx
        self.t0 = bars.index[0]
        # position on the 09:30-aligned grid (a missing bar leaves a NaN hole)
        k = ((bars.index - self.t0) / BAR).astype(int)
        n = int(k.max()) + 1
        self.O, self.H, self.L, self.C = (np.full(n, np.nan) for _ in range(4))
        for arr, col in ((self.O, "Open"), (self.H, "High"), (self.L, "Low"), (self.C, "Close")):
            arr[k] = bars[col].to_numpy(float)
        self.n = n
        self.op = float(self.O[0])
        self.atr = ctx.atr_pct / 100
        self.vix = ctx.vix_prev
        self.mv = (self.C / self.op - 1) / self.atr
        self.hi = np.fmax.accumulate(self.H)
        self.lo = np.fmin.accumulate(self.L)

    def close_time(self, b: int) -> pd.Timestamp:
        return self.t0 + (b + 1) * BAR

    def has(self, b: int) -> bool:
        return 0 <= b < self.n and np.isfinite(self.C[b])


# ------------------------------------------------------------------ rules ---
class Rule:
    name = ""
    tier = "C"
    vix_side = None   # "high": needs prior VIX > VIX_GATE; "low": needs <= VIX_GATE; None: either
    last_m = 360      # latest decision, minutes after 09:30 (bounds how long fast mode watches)

    def possible(self, ctx) -> bool:
        if self.vix_side == "high":
            return ctx.vix_prev > config.VIX_GATE
        if self.vix_side == "low":
            return ctx.vix_prev <= config.VIX_GATE
        return True

    def candidates(self, day: DayBars) -> list:
        raise NotImplementedError


def _od_events(day: DayBars, k=0.35, cps=(30, 60)):
    """(b, dir) of the first checkpoint with |mv| >= k (VIX not applied), or None."""
    for m in cps:
        b = bar_of(m)
        if not day.has(b):
            return None
        if abs(day.mv[b]) >= k:
            return b, int(np.sign(day.mv[b]))
    return None


class OpeningDrive(Rule):
    name, tier = "opening_drive", "A"
    vix_side, last_m = "high", 60

    def candidates(self, day):
        ev = _od_events(day, config.OD_K)
        return [ev] if ev and day.vix > config.VIX_GATE else []


class OpeningDriveFailure(Rule):
    name, tier = "od_failure", "A"
    vix_side, last_m = "high", 270

    def candidates(self, day):
        od = OpeningDrive().candidates(day)
        if not od:
            return []
        b0, s = od[0]
        thr = day.op * (1 - s * config.ODF_MARGIN * day.atr)
        for b in range(b0 + 1, min(bar_of(minutes(config.ODF_DEADLINE)), day.n - 1) + 1):
            cl = day.C[b]
            if (s > 0 and cl < thr) or (s < 0 and cl > thr):
                return [(b, -s)]
        return []


F2_CHECKS = [minutes(f"{h}:{m:02d}") for h in range(11, 15) for m in (0, 30)]  # 11:00 .. 14:30


def _regime(day, k, pos_min=0.75):
    out = []
    for m in F2_CHECKS:
        b = bar_of(m)
        if not day.has(b):
            continue
        rng = day.hi[b] - day.lo[b]
        if not rng > 0:
            continue
        pos = (day.C[b] - day.lo[b]) / rng
        mv = day.mv[b]
        if mv >= k and pos >= pos_min:
            out.append((b, 1))
        elif mv <= -k and pos <= 1 - pos_min:
            out.append((b, -1))
    return out


class TrendContinuation(Rule):
    name, tier = "trend_continuation", "B"
    vix_side, last_m = "high", 300

    def candidates(self, day):
        if not day.vix > config.VIX_GATE:
            return []
        od = OpeningDrive().candidates(day)
        od_dir = od[0][1] if od else 0
        return [(b, s) for b, s in _regime(day, config.F2_K) if s != od_dir]


class TrendContLowVix(Rule):
    name, tier = "trend_cont_lowvix", "C"
    vix_side, last_m = "low", 300

    def candidates(self, day):
        return _regime(day, 0.75) if day.vix <= config.VIX_GATE else []


class OpeningDriveLowVix(Rule):
    name, tier = "od_lowvix", "C"
    vix_side, last_m = "low", 60

    def candidates(self, day):
        ev = _od_events(day, config.OD_K)
        return [ev] if ev and day.vix <= config.VIX_GATE else []


class Pullback(Rule):
    name, tier = "pullback", "C"
    vix_side, last_m = "high", 330

    def candidates(self, day, k=0.5, depth=0.25):
        if not day.vix > config.VIX_GATE:
            return []
        out, last = [], -99
        a = day.atr * day.op
        H, L, C, O = day.H, day.L, day.C, day.O
        for b in range(bar_of(60), min(bar_of(330), day.n - 1) + 1):
            mv = day.mv[b]
            if not np.isfinite(mv) or abs(mv) < k:
                continue
            if mv > 0:
                j = int(np.nanargmax(H[:b]))
                ext = H[j]
                pb = ext - np.nanmin(L[j:b])
                ok = pb >= depth * a and C[b] > H[b - 1] and C[b] > O[b] and C[b] < ext
                s = 1
            else:
                j = int(np.nanargmin(L[:b]))
                ext = L[j]
                pb = np.nanmax(H[j:b]) - ext
                ok = pb >= depth * a and C[b] < L[b - 1] and C[b] < O[b] and C[b] > ext
                s = -1
            if ok and b - last > 1:
                out.append((b, s))
                last = b
        return out


class PMBreak(Rule):
    name, tier = "pm_break", "C"
    vix_side, last_m = "high", 360

    def candidates(self, day):
        br = bar_of(270)
        if not day.vix > config.VIX_GATE or not day.has(br):
            return []
        mv = day.mv[br]
        if abs(mv) < 0.5:
            return []
        tdir = 1 if mv > 0 else -1
        hi, lo = day.hi[br], day.lo[br]
        for b in range(bar_of(275), min(bar_of(360), day.n - 1) + 1):
            cl = day.C[b]
            s = 1 if cl > hi else (-1 if cl < lo else 0)
            if s:
                return [(b, s)] if s == tdir else []
        return []


def _level_cross(day, levels, hold=2, first_m=30, last_m=330):
    out = []
    C = day.C
    for lv, only in levels:
        if not np.isfinite(lv):
            continue
        for x in range(1, bar_of(last_m) - hold + 1):
            bd = x + hold
            if bd > day.n - 1:
                break
            if 5 * (bd + 1) < first_m:
                continue
            prev, cur = C[x - 1], C[x]
            s = 1 if (prev <= lv < cur) else (-1 if (prev >= lv > cur) else 0)
            if s == 0 or (only and s != only):
                continue
            seg = C[x + 1:bd + 1]
            held = np.all(seg > lv) if s > 0 else np.all(seg < lv)
            if held:
                out.append((bd, s))
                break
    return out


def _aligned(day, b, s):
    return np.sign(day.mv[b]) == s


class PDHLReclaim(Rule):
    name, tier = "pdhl_reclaim", "C"
    vix_side, last_m = None, 330

    def candidates(self, day):
        ev = _level_cross(day, [(day.ctx.prev_high, 1), (day.ctx.prev_low, -1)])
        return [(b, s) for b, s in ev if not _aligned(day, b, s)]


class RoundLevel(Rule):
    name, tier = "round_level", "C"
    vix_side, last_m = None, 330

    def candidates(self, day):
        # config.ROUND_STEP SPY levels ($1 by default; R3 applied SPX's 25 to SPY by mistake). Index-scale prices
        # (> 2000: SPX, or the SPX CFD used for long backtests) use 10x the step = SPX 25.
        step = config.ROUND_STEP * (10 if day.op > 2000 else 1)
        q0, q1 = int(np.floor(day.op * 0.97 / step)), int(np.ceil(day.op * 1.03 / step))
        ev = _level_cross(day, [(step * q, 0) for q in range(q0, q1 + 1)])
        return [(b, s) for b, s in ev if (not _aligned(day, b, s)) or day.vix <= config.VIX_GATE]


class IBFade(Rule):
    name, tier = "ib_fade", "C"
    vix_side, last_m = None, 330

    def candidates(self, day, ibw=0.5, within=3):
        ib = bar_of(60)
        if not day.has(ib):
            return []
        hi, lo = day.hi[ib], day.lo[ib]
        if (hi - lo) > ibw * day.atr * day.op:
            return []
        out, fired = [], {1: False, -1: False}
        for b in range(bar_of(65), min(bar_of(330), day.n - 1) + 1):
            cl = day.C[b]
            past = day.C[max(ib + 1, b - within):b]
            if len(past) == 0 or not (lo <= cl <= hi):
                continue
            if (past > hi).any() and not fired[-1]:
                fired[-1] = True
                if _aligned(day, b, -1):
                    out.append((b, -1))
            elif (past < lo).any() and not fired[1]:
                fired[1] = True
                if _aligned(day, b, 1):
                    out.append((b, 1))
        return out


RULES = {r.name: r for r in (OpeningDrive, OpeningDriveFailure, TrendContinuation, TrendContLowVix,
                             OpeningDriveLowVix, Pullback, PMBreak, PDHLReclaim, RoundLevel, IBFade)}


def active_rules() -> list:
    unknown = [n for n in config.SIGNALS if n not in RULES]
    if unknown:
        raise ValueError(f"unknown rule(s) in SIGNALS: {unknown}; known: {sorted(RULES)}")
    rules = [RULES[n]() for n in config.SIGNALS]
    if not config.TIER_C_ENABLED:
        rules = [r for r in rules if r.tier != "C"]
    return rules


# ---------------------------------------------------------------- alerts ---
@dataclass
class Alert:
    kind: str                 # rule name
    direction: str            # "bullish" | "bearish"
    timestamp: pd.Timestamp   # START of the 5-minute bar the decision was made on
    price: float              # that bar's close
    open_price: float         # today's 09:30 open
    atr_pct: float
    vix_prev: float
    move_pct: float           # (close / open - 1) in %
    grade: str = "C"          # tier: A / B / C
    reasons: list = field(default_factory=list)

    @property
    def bar_close(self) -> pd.Timestamp:
        return self.timestamp + BAR

    @property
    def sign(self) -> int:
        return 1 if self.direction == "bullish" else -1

    @property
    def size_tier(self) -> str:
        """Expected move SIZE from ATR14% (not confidence)."""
        lo, hi = config.ATR_TIER_CUTS
        return "LOW" if self.atr_pct < lo else ("MEDIUM" if self.atr_pct <= hi else "HIGH")


def candidates_at(day: DayBars, rules, b: int) -> list:
    """(rule, direction) candidates whose decision bar is b, highest tier first."""
    out = []
    for r in rules:
        for bb, s in r.candidates(day):
            if bb == b:
                out.append((r, s))
    return sorted(out, key=lambda x: TIER_RANK[x[0].tier])


def combine(t: pd.Timestamp, cands: list, sent: list) -> list:
    """Which candidates at bar-close time t may be sent, given today's sent alerts
    (list of dicts with bar_close, direction, kind). Research s23_combined.combine()."""
    out = []
    sent = list(sent)
    limit = t.normalize() + pd.Timedelta(minutes=9 * 60 + 30 + minutes(config.LAST_ALERT_TIME_ET))
    for r, s in cands:
        if t > limit or len(sent) >= config.MAX_ALERTS_PER_DAY:
            continue
        d = "bullish" if s > 0 else "bearish"
        if any(pd.Timestamp(x["bar_close"]) == t and x["direction"] == d for x in sent):
            continue
        last_t = max((pd.Timestamp(x["bar_close"]) for x in sent), default=None)
        if r.name != "od_failure" and last_t is not None and t - last_t < pd.Timedelta(
                minutes=config.COOLDOWN_MINUTES):
            continue
        out.append((r, s))
        sent.append({"bar_close": t.isoformat(), "direction": d, "kind": r.name})
    return out


def make_alert(day: DayBars, rule, b: int, s: int) -> Alert:
    cl = float(day.C[b])
    mv = cl / day.op - 1
    return Alert(kind=rule.name, direction="bullish" if s > 0 else "bearish", timestamp=day.close_time(b) - BAR,
                 price=cl, open_price=day.op, atr_pct=day.ctx.atr_pct, vix_prev=day.vix, move_pct=100 * mv,
                 grade=rule.tier,
                 reasons=[f"{rule.name}: {100 * mv:+.2f}% from the open ({mv / day.atr:+.2f} x ATR14 "
                          f"{day.ctx.atr_pct:.2f}%), prior VIX {day.vix:.1f}"])
