"""
Technical indicators + support/resistance zone detection.

Deliberately built from well-known, explainable building blocks rather
than anything exotic -- every alert this bot fires should be traceable
back to a specific rule you can see and question, not a black box.

Indicators:
  - Session VWAP (resets each trading day)
  - EMA fast/slow (trend)
  - RSI (momentum)
  - ATR (volatility -- used to size zone widths so thresholds scale with
    how choppy the day is, instead of being fixed dollar amounts)

Support/resistance zones come from:
  - Swing highs/lows ("fractals"): local extremes over the lookback window
  - Prior day's high / low / close
  - Today's opening range (first 30 minutes' high/low)
  Nearby levels are merged into zones so you don't get five alerts for
  what's really one area of interest.
"""
from dataclasses import dataclass

import numpy as np
import pandas as pd

import config


def add_core_indicators(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()

    # Session VWAP: cumulative sum resets at the start of each calendar day
    # (in ET, since data.py already converts the index to America/New_York).
    typical_price = (df["High"] + df["Low"] + df["Close"]) / 3
    day = df.index.date
    pv = typical_price * df["Volume"]
    df["_day"] = day
    df["VWAP"] = pv.groupby(df["_day"]).cumsum() / df["Volume"].groupby(df["_day"]).cumsum()

    df[f"EMA{config.EMA_FAST}"] = df["Close"].ewm(span=config.EMA_FAST, adjust=False).mean()
    df[f"EMA{config.EMA_SLOW}"] = df["Close"].ewm(span=config.EMA_SLOW, adjust=False).mean()

    df["RSI"] = _rsi(df["Close"], config.RSI_LEN)
    df["ATR"] = _atr(df, config.ATR_LEN)

    df["VolAvg"] = df["Volume"].rolling(20, min_periods=5).mean()

    df = df.drop(columns=["_day"])
    return df


def _rsi(close: pd.Series, length: int) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / length, adjust=False, min_periods=length).mean()
    avg_loss = loss.ewm(alpha=1 / length, adjust=False, min_periods=length).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    rsi = 100 - (100 / (1 + rs))
    # avg_loss == 0 makes `rs` NaN (division by the NaN we just substituted
    # in above), which used to fall through to a blanket fillna(50) --
    # silently reporting a flawless, zero-pullback uptrend as "neutral"
    # momentum instead of maximally bullish. Resolve those correctly:
    # RSI 100 where there were real gains and literally zero losses, RSI
    # 50 only for the genuinely flat case (no movement at all -- avg_gain
    # and avg_loss both 0). Warmup-period NaNs (avg_loss itself NaN, not
    # yet 0) pass through this unchanged and are still caught by the
    # trailing fillna(50) below, same as before.
    rsi = rsi.where(avg_loss != 0, np.where(avg_gain > 0, 100.0, 50.0))
    return rsi.fillna(50)


def _atr(df: pd.DataFrame, length: int) -> pd.Series:
    high, low, close = df["High"], df["Low"], df["Close"]
    prev_close = close.shift(1)
    tr = pd.concat(
        [high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1
    ).max(axis=1)
    return tr.ewm(alpha=1 / length, adjust=False, min_periods=length).mean()


def htf_trend(df: pd.DataFrame, resample_minutes: int = None, ema_fast: int = None, ema_slow: int = None) -> str:
    """Reads the trend on a slower timeframe by resampling the SAME bars
    already passed in -- no extra network fetch needed, and automatically
    walk-forward safe (it only ever sees bars up to "now", exactly like
    everything else detect_signals() looks at).

    Returns "bullish" when the resampled close sits above both a fast and
    slow EMA on that slower timeframe (in that order), "bearish" for the
    mirror case, and "neutral" when there's no clean stack (choppy or
    transitioning) or not enough higher-timeframe bars have accumulated
    yet to judge -- e.g. early in the trading history the bot has, or
    right after a big change to HTF_RESAMPLE_MINUTES/HTF_EMA_SLOW."""
    resample_minutes = resample_minutes or config.HTF_RESAMPLE_MINUTES
    ema_fast = ema_fast or config.HTF_EMA_FAST
    ema_slow = ema_slow or config.HTF_EMA_SLOW

    if df.empty:
        return "neutral"

    htf = df.resample(f"{resample_minutes}min", label="left", closed="left").agg({
        "Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum",
    }).dropna(subset=["Close"])

    if len(htf) < ema_slow + 1:
        return "neutral"

    ema_f = htf["Close"].ewm(span=ema_fast, adjust=False).mean().iloc[-1]
    ema_s = htf["Close"].ewm(span=ema_slow, adjust=False).mean().iloc[-1]
    close = htf["Close"].iloc[-1]

    if close > ema_f > ema_s:
        return "bullish"
    if close < ema_f < ema_s:
        return "bearish"
    return "neutral"


@dataclass
class Zone:
    level: float
    kind: str  # "swing_high", "swing_low", "prior_day_high", "prior_day_low",
               # "prior_day_close", "opening_range_high", "opening_range_low"
    touches: int = 1

    def label(self) -> str:
        names = {
            "swing_high": "swing high",
            "swing_low": "swing low",
            "prior_day_high": "prior day high",
            "prior_day_low": "prior day low",
            "prior_day_close": "prior day close",
            "opening_range_high": "opening range high",
            "opening_range_low": "opening range low",
        }
        return names.get(self.kind, self.kind)


def find_swings(df: pd.DataFrame, strength: int = None) -> list[Zone]:
    """Fractal-based swing highs/lows: a bar is a swing high if its High is
    the max within +/- `strength` bars, similarly for swing lows."""
    strength = strength or config.SWING_STRENGTH
    zones = []
    highs, lows = df["High"].values, df["Low"].values
    n = len(df)
    for i in range(strength, n - strength):
        window_h = highs[i - strength : i + strength + 1]
        if highs[i] == window_h.max() and (window_h == highs[i]).sum() == 1:
            zones.append(Zone(level=float(highs[i]), kind="swing_high"))
        window_l = lows[i - strength : i + strength + 1]
        if lows[i] == window_l.min() and (window_l == lows[i]).sum() == 1:
            zones.append(Zone(level=float(lows[i]), kind="swing_low"))
    return zones


def prior_day_levels(df: pd.DataFrame) -> list[Zone]:
    days = sorted(set(df.index.date))
    if len(days) < 2:
        return []
    prior = days[-2]
    prior_bars = df[df.index.date == prior]
    if prior_bars.empty:
        return []
    return [
        Zone(level=float(prior_bars["High"].max()), kind="prior_day_high"),
        Zone(level=float(prior_bars["Low"].min()), kind="prior_day_low"),
        Zone(level=float(prior_bars["Close"].iloc[-1]), kind="prior_day_close"),
    ]


def opening_range_levels(df: pd.DataFrame) -> list[Zone]:
    today = sorted(set(df.index.date))[-1]
    today_bars = df[df.index.date == today]
    if today_bars.empty:
        return []
    start = today_bars.index[0]
    window = today_bars[today_bars.index < start + pd.Timedelta(minutes=30)]
    if window.empty:
        return []
    return [
        Zone(level=float(window["High"].max()), kind="opening_range_high"),
        Zone(level=float(window["Low"].min()), kind="opening_range_low"),
    ]


def build_zones(df: pd.DataFrame) -> list[Zone]:
    """Collect all candidate levels and merge ones that are close together
    (within ZONE_MERGE_ATR_MULT * current ATR) into a single zone."""
    if df.empty or "ATR" not in df.columns:
        return []
    atr = df["ATR"].iloc[-1]
    if pd.isna(atr) or atr <= 0:
        return []

    candidates = find_swings(df) + prior_day_levels(df) + opening_range_levels(df)
    if not candidates:
        return []

    candidates.sort(key=lambda z: z.level)
    merged: list[Zone] = []
    merge_dist = atr * config.ZONE_MERGE_ATR_MULT

    for z in candidates:
        if merged and abs(z.level - merged[-1].level) <= merge_dist:
            prev = merged[-1]
            total = prev.touches + z.touches
            new_level = (prev.level * prev.touches + z.level * z.touches) / total
            # Prefer the more "official" kind label (prior day / opening
            # range levels are more meaningful than a lone swing point).
            kind = z.kind if "swing" not in z.kind else prev.kind
            merged[-1] = Zone(level=new_level, kind=kind, touches=total)
        else:
            merged.append(z)

    return merged
