"""
Bar history for the replay: pluggable source, cached on disk.

Sources (`--bars` on the CLI):
  cache      (default) the accumulating SPY 5m store at
             .long-horizon/spy-alert-bot-upgrade/cache/SPY_5m.csv. `--refresh-data`
             pulls Yahoo's last 60 days of 5m bars and merges them in, so the
             store grows every time it is refreshed (Yahoo only serves 60 days).
             Seeded from the audit's snapshot if present.
  <path>     any CSV/parquet with a datetime column/index and OHLCV columns
             (any case). 1-minute files are resampled to 5 minutes.

Everything is normalised to: tz-aware America/New_York index, columns
Open/High/Low/Close/Volume (float), regular session only (09:30-15:55 bar opens),
sorted, de-duplicated. Incomplete sessions (today's, while the market is still
open) are dropped so the replay never sees a half-finished day as a full one.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import pandas as pd

ET = "America/New_York"
REPO = Path(__file__).resolve().parents[1]
RUN_DIR = REPO / ".long-horizon" / "spy-alert-bot-upgrade"
CACHE_DIR = RUN_DIR / "cache"
DEFAULT_STORE = CACHE_DIR / "SPY_5m.csv"
SEED_FILES = [RUN_DIR / "audit" / "cache" / "spy_5m_60d.csv"]


def normalise(df: pd.DataFrame, base_minutes: int = 5) -> pd.DataFrame:
    df = df.copy()
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    lower = {c.lower(): c for c in df.columns}
    if not isinstance(df.index, pd.DatetimeIndex):
        for cand in ("datetime", "timestamp", "ts_et", "ts", "date", "time"):
            if cand in lower:
                df = df.set_index(lower[cand])
                break
        first = str(df.index[0])
        if re.search(r"([+-]\d\d:?\d\d|Z)$", first):  # explicit offsets (may mix EST/EDT)
            df.index = pd.to_datetime(df.index, utc=True)
        else:  # naive wall-clock times are taken as New York time
            df.index = pd.to_datetime(df.index)
    if df.index.tz is None:
        df.index = df.index.tz_localize(ET, ambiguous="NaT", nonexistent="NaT")
        df = df[df.index.notna()]
    df.index = df.index.tz_convert(ET)
    df = df.rename(columns={lower[k]: k.title() for k in ("open", "high", "low", "close", "volume") if k in lower})
    if "Volume" not in df.columns:
        # e.g. the HistData SPX CFD: no volume. Constant volume keeps the bot
        # running, but its volume-confirmed rules (bounce/breakout) can never fire.
        print("[bars] WARNING: source has no Volume column; using a constant 1.0")
        df["Volume"] = 1.0
    df = df[["Open", "High", "Low", "Close", "Volume"]].astype(float).dropna()
    import market_calendar
    trading = {d: market_calendar.is_trading_day(d) for d in set(df.index.date)}
    df = df[[trading[d] for d in df.index.date]]  # sources like CFDs also trade on NYSE holidays
    df = df[~df.index.duplicated(keep="last")].sort_index()
    t = df.index.hour * 60 + df.index.minute
    df = df[(t >= 9 * 60 + 30) & (t < 16 * 60)]
    # Half days: NYSE closes at 13:00. Sources like Alpaca SIP (post-market prints) and the CFD keep
    # trading after that; those bars are not part of the regular session ("by the close" scoring).
    early = {d for d in set(df.index.date) if market_calendar.is_early_close(d)}
    if early:
        t = df.index.hour * 60 + df.index.minute
        late = pd.Series(df.index.date, index=df.index).isin(early).to_numpy() & (t >= 13 * 60)
        df = df[~late]
    step = pd.Series(df.index).diff().dt.total_seconds().div(60).dropna()
    if len(step) and step.mode().iloc[0] < base_minutes:
        agg = {"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"}
        df = df.resample(f"{base_minutes}min", label="left", closed="left").agg(agg).dropna(subset=["Close"])
    df.index.name = "Datetime"
    return df


def drop_incomplete_today(df: pd.DataFrame, now=None) -> pd.DataFrame:
    now = pd.Timestamp.now(tz=ET) if now is None else now
    if now.hour * 60 + now.minute < 16 * 60 + 15:
        df = df[df.index.date != now.date()]
    return df


def read_any(path, base_minutes: int = 5) -> pd.DataFrame:
    path = str(path)
    if path.endswith(".parquet"):
        raw = pd.read_parquet(path)
    else:
        raw = pd.read_csv(path)
    return normalise(raw, base_minutes=base_minutes)


def fetch_yahoo(symbol: str = "SPY", interval: str = "5m", period: str = "60d") -> pd.DataFrame:
    import yfinance as yf
    raw = yf.download(symbol, interval=interval, period=period, progress=False, auto_adjust=False, prepost=False)
    if raw.empty:
        raise RuntimeError("yfinance returned no data")
    return drop_incomplete_today(normalise(raw))


def update_store(store: Path = DEFAULT_STORE, refresh: bool = False) -> pd.DataFrame:
    """Load the accumulating store; seed it from SEED_FILES; optionally merge in
    a fresh Yahoo pull. Newer data wins on overlapping timestamps."""
    parts = []
    if store.exists():
        parts.append(read_any(store))
    else:
        parts += [read_any(p) for p in SEED_FILES if p.exists()]
    if refresh or not parts:
        parts.append(fetch_yahoo())
    df = pd.concat(parts)
    df = drop_incomplete_today(df[~df.index.duplicated(keep="last")].sort_index())
    store.parent.mkdir(parents=True, exist_ok=True)
    tmp = store.with_suffix(".tmp")
    df.to_csv(tmp)
    os.replace(tmp, store)
    return df


def load_bars(source: str = "cache", refresh: bool = False) -> pd.DataFrame:
    if source == "cache":
        return update_store(refresh=refresh)
    return drop_incomplete_today(read_any(source))


DAILY_SEEDS = {"SPY": RUN_DIR / "research" / "cache" / "spy_daily.csv",
               "^VIX": RUN_DIR / "research" / "cache" / "vix_daily.csv"}


def load_daily(symbol: str, refresh: bool = False) -> pd.DataFrame:
    """Daily OHLC for `symbol` (yfinance, unadjusted), cached in the run's cache dir.
    The replay serves it point-in-time (only dates before the simulated day)."""
    p = CACHE_DIR / f"daily_{symbol.replace('^', '')}.csv"
    if p.exists() and not refresh:
        d = pd.read_csv(p, index_col=0, parse_dates=True)
    elif not refresh and symbol in DAILY_SEEDS and DAILY_SEEDS[symbol].exists():
        d = pd.read_csv(DAILY_SEEDS[symbol], index_col=0, parse_dates=True)
    else:
        import yfinance as yf
        d = yf.download(symbol, interval="1d", period="max", progress=False, auto_adjust=False, threads=False)
        if isinstance(d.columns, pd.MultiIndex):
            d.columns = d.columns.get_level_values(0)
        d.index = pd.to_datetime(d.index).tz_localize(None)
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        d.to_csv(p)
    d.columns = [c.title() for c in d.columns]
    return d[["Open", "High", "Low", "Close"]].astype(float).dropna()


def daily_from_bars(bars: pd.DataFrame) -> pd.DataFrame:
    """Regular-session daily OHLC rebuilt from intraday bars (for sources like the
    CFD, whose own daily range is what the research used for ATR14%)."""
    agg = {"Open": "first", "High": "max", "Low": "min", "Close": "last"}
    d = bars.groupby(bars.index.date).agg(agg)
    d.index = pd.to_datetime(d.index)
    return d


def session_dates(df: pd.DataFrame) -> list:
    return sorted(set(df.index.date))
