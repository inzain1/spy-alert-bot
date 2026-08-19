"""
Market data fetching.

Uses yfinance (free, no API key) to pull recent intraday bars for the
configured symbol. This is unofficial (scrapes Yahoo Finance) so it can
occasionally hiccup -- main.py treats a fetch failure as "skip this cycle"
rather than crashing the whole run.

If you later upgrade to a paid feed (Polygon.io, Tradier, Alpaca, etc.)
for real options data, this is the only file you should need to swap out --
everything downstream just expects a DataFrame with columns
[Open, High, Low, Close, Volume] indexed by tz-aware timestamps.
"""
import pandas as pd
import yfinance as yf

import config


def interval_minutes(interval: str) -> int:
    """Parses a yfinance-style interval string (e.g. "5m") into minutes.
    Only minute-based intervals are supported -- that's the only kind this
    project uses (see config.INTERVAL). Not private (no leading
    underscore) since alerts.py also reuses this -- to turn a signal's
    bar-open timestamp into the bar's close time for display, see
    alerts.format_embed()."""
    if interval.endswith("m"):
        return int(interval[:-1])
    raise ValueError(f"Unsupported interval format: {interval!r}")


def fetch_bars(symbol: str = None, interval: str = None, period: str = None, now=None) -> pd.DataFrame:
    symbol = symbol or config.SYMBOL
    interval = interval or config.INTERVAL
    period = period or config.LOOKBACK_PERIOD

    df = yf.download(
        symbol,
        interval=interval,
        period=period,
        progress=False,
        auto_adjust=False,
        prepost=False,
    )

    if df.empty:
        return df

    # yfinance sometimes returns a MultiIndex column set (esp. for a single
    # ticker in newer versions) -- flatten it.
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)

    df = df.rename(columns=str.title)
    df = df[["Open", "High", "Low", "Close", "Volume"]].copy()

    # Normalize to US/Eastern so market-hours logic (opening range, prior
    # day levels, etc.) is unambiguous regardless of where the bot runs.
    if df.index.tz is None:
        df.index = df.index.tz_localize("UTC")
    df.index = df.index.tz_convert("America/New_York")

    df = df.dropna(how="any")

    # Drop the most recent bar if it's still "in progress" -- yfinance can
    # hand back a live, partially-formed bar for the interval currently
    # under way (one that opened moments ago), and that bar's Volume in
    # particular is nowhere close to a full period's worth yet. Left in,
    # this systematically tanks the volume conviction sub-score on every
    # trend alert (see signals._score_conviction) -- main.py runs right
    # around each interval boundary, so it was catching this on
    # essentially every cycle. Not a data-quality glitch: a bar that's
    # only seconds old genuinely does have near-zero volume so far.
    if not df.empty:
        now_et = now or pd.Timestamp.now(tz="America/New_York")
        bar_end = df.index[-1] + pd.Timedelta(minutes=interval_minutes(interval))
        if now_et < bar_end:
            df = df.iloc[:-1]

    return df


def is_market_hours(now=None) -> bool:
    """Rough regular-hours check (9:30-16:00 ET, Mon-Fri). Does not account
    for market holidays -- on a holiday the bot will just find no fresh
    bars and skip the cycle, so this is a cheap optimization, not a
    correctness requirement."""
    import datetime
    import pytz

    tz = pytz.timezone("America/New_York")
    now = now or datetime.datetime.now(tz)
    if now.weekday() >= 5:
        return False
    open_t = now.replace(hour=9, minute=30, second=0, microsecond=0)
    close_t = now.replace(hour=16, minute=0, second=0, microsecond=0)
    return open_t <= now <= close_t
