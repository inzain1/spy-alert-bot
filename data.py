"""
Market data (free, yfinance; no API key).

Three inputs, all checked before use. Any failed, empty or stale fetch raises
DataError, and the caller sends nothing (PLAN section 5, must-fail (d)):

  fetch_context(now)   prior-session values known before today's open:
                       ATR14% from SPY daily bars and the prior ^VIX close.
  fetch_today(now)     today's completed SPY 5-minute bars.

yfinance is unofficial (it scrapes Yahoo), so it can fail or lag; that is why
every fetch is validated instead of trusted.
"""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd
import yfinance as yf

import config
import market_calendar

ET = "America/New_York"
BAR = pd.Timedelta(minutes=5)


class DataError(Exception):
    """A fetch failed, came back empty, or is stale. Never alert on it."""


def _download(symbol: str, interval: str, period: str) -> pd.DataFrame:
    try:
        df = yf.download(symbol, interval=interval, period=period, progress=False,
                         auto_adjust=False, prepost=False, threads=False)
    except Exception as exc:  # network / parsing / rate limit
        raise DataError(f"{symbol} {interval} fetch failed ({type(exc).__name__}: {exc})") from exc
    if df is None or df.empty:
        raise DataError(f"{symbol} {interval} fetch returned no rows")
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df = df.rename(columns=str.title)
    missing = {"Open", "High", "Low", "Close"} - set(df.columns)
    if missing:
        raise DataError(f"{symbol} {interval} fetch lacks columns {sorted(missing)}")
    df = df[["Open", "High", "Low", "Close"]].astype(float).dropna(how="any")
    if df.empty:
        raise DataError(f"{symbol} {interval} fetch has no complete rows")
    idx = pd.DatetimeIndex(df.index)
    df.index = idx.tz_localize("UTC").tz_convert(ET) if idx.tz is None and interval != "1d" else idx
    return df.sort_index()


def _daily_dates(df: pd.DataFrame) -> list:
    idx = pd.DatetimeIndex(df.index)
    if idx.tz is not None:
        idx = idx.tz_convert(ET)
    return [ts.date() for ts in idx]


@dataclass
class Context:
    """Daily values known before today's open."""
    day: object            # today's date
    prev_close: float      # prior session's SPY close
    atr_pct: float         # ATR14 in % of price
    vix_prev: float        # prior session's ^VIX close
    prev_day: object       # date of the prior session
    prev_high: float = float("nan")   # prior session's high / low (regular session)
    prev_low: float = float("nan")


def fetch_context(now) -> Context:
    now = pd.Timestamp(now).tz_convert(ET)
    today = now.date()
    prev_day = market_calendar.previous_trading_day(today)

    spy = _download(config.SYMBOL, "1d", "3mo")
    spy = spy.assign(_d=_daily_dates(spy))
    spy = spy[spy["_d"] < today]                     # today's row (if any) is still forming
    spy = spy[[market_calendar.is_trading_day(d) for d in spy["_d"]]]   # never a holiday row (see ^VIX below)
    if spy.empty or spy["_d"].iloc[-1] != prev_day:
        last = spy["_d"].iloc[-1] if len(spy) else None
        raise DataError(f"{config.SYMBOL} daily is stale: last completed session {last}, expected {prev_day}")
    n = config.ATR_DAYS
    if len(spy) < n + 1:
        raise DataError(f"{config.SYMBOL} daily has {len(spy)} sessions, need {n + 1} for ATR{n}")
    pc = spy["Close"].shift(1)
    tr = (pd.concat([spy["High"], pc], axis=1).max(axis=1) - pd.concat([spy["Low"], pc], axis=1).min(axis=1)) / pc
    atr_pct = 100 * float(tr.iloc[-n:].mean())

    vix = _download(config.VIX_SYMBOL, "1d", "1mo")
    vix = vix.assign(_d=_daily_dates(vix))
    vix = vix[vix["_d"] < today]
    # yfinance's ^VIX history has rows on some NYSE holidays (2026: Memorial Day, Labor Day, Thanksgiving).
    # Such a row is not a session: without this the staleness check below took it for a wrong date and the
    # bot stayed silent the whole next session (bug found in the W3 holdout replay).
    vix = vix[[market_calendar.is_trading_day(d) for d in vix["_d"]]]
    if vix.empty or vix["_d"].iloc[-1] != prev_day:
        last = vix["_d"].iloc[-1] if len(vix) else None
        raise DataError(f"{config.VIX_SYMBOL} daily is stale: last close {last}, expected {prev_day}")
    return Context(day=today, prev_close=float(spy["Close"].iloc[-1]), atr_pct=atr_pct,
                   vix_prev=float(vix["Close"].iloc[-1]), prev_day=prev_day,
                   prev_high=float(spy["High"].iloc[-1]), prev_low=float(spy["Low"].iloc[-1]))


def fetch_today(now) -> pd.DataFrame:
    """Today's COMPLETED 5-minute bars (bar end <= now), regular session only.
    The still-forming bar that Yahoo also returns is dropped: using it would
    mean deciding on a bar before it has closed."""
    now = pd.Timestamp(now).tz_convert(ET)
    df = _download(config.SYMBOL, config.INTERVAL, "5d")
    df = df[df.index.date == now.date()]
    t = df.index.hour * 60 + df.index.minute
    df = df[(t >= 9 * 60 + 30) & (t < 16 * 60)]
    df = df[df.index + BAR <= now]
    if df.empty:
        raise DataError(f"no completed {config.SYMBOL} 5m bars for {now.date()} yet")
    if df.index[0].strftime("%H:%M") != "09:30":
        raise DataError(f"today's first {config.SYMBOL} bar is {df.index[0].strftime('%H:%M')}, not 09:30")
    return df
