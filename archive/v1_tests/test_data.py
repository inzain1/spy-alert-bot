"""
Offline regression test for data.fetch_bars()'s "drop the still-forming
last bar" trim -- added after a real bug: yfinance can hand back a live,
partially-formed bar for the interval currently in progress, and left in,
its near-zero Volume tanks the volume conviction sub-score on every trend
alert (main.py runs right around each interval boundary, so it hit this
on essentially every cycle -- confirmed live, every alert reading exactly
"0/10 (0.0x recent average)"). Monkeypatches yfinance.download so this
runs with no network call.
"""
from unittest.mock import patch

import pandas as pd

import data


def _fake_download(bar_end_et: pd.Timestamp, interval_minutes: int = 5, n: int = 10) -> pd.DataFrame:
    """Build a fake yfinance-shaped DataFrame whose last bar's interval
    ends exactly at bar_end_et (i.e. it opened bar_end_et - interval)."""
    idx = pd.date_range(
        end=bar_end_et - pd.Timedelta(minutes=interval_minutes),
        periods=n, freq=f"{interval_minutes}min", tz="America/New_York",
    )
    return pd.DataFrame({
        "Open": [640.0] * n, "High": [640.5] * n, "Low": [639.5] * n,
        "Close": [640.2] * n, "Volume": [1_000_000] * n,
    }, index=idx)


def test_data():
    interval = "5m"
    bar_end = pd.Timestamp("2026-08-17 15:10:00", tz="America/New_York")

    # Case 1: the last bar's interval has already fully elapsed by "now"
    # (e.g. main.py runs a few seconds after the bar closes) -- should be
    # kept as-is.
    fake_df = _fake_download(bar_end)
    now_complete = bar_end + pd.Timedelta(seconds=5)
    with patch.object(data.yf, "download", return_value=fake_df.copy()):
        df = data.fetch_bars(symbol="SPY", interval=interval, period="2d", now=now_complete)
    assert len(df) == len(fake_df), \
        f"expected the completed last bar to be kept, got {len(df)} rows (started with {len(fake_df)})"
    assert df.index[-1] == fake_df.index[-1]
    print(f"Complete-bar case: kept all {len(df)} rows, last bar {df.index[-1]}")

    # Case 2: "now" falls BEFORE the last bar's interval has elapsed --
    # i.e. yfinance handed back a still-forming bar -- should be dropped.
    fake_df2 = _fake_download(bar_end)
    now_forming = bar_end - pd.Timedelta(seconds=5)
    with patch.object(data.yf, "download", return_value=fake_df2.copy()):
        df2 = data.fetch_bars(symbol="SPY", interval=interval, period="2d", now=now_forming)
    assert len(df2) == len(fake_df2) - 1, \
        f"expected the still-forming last bar to be dropped, got {len(df2)} rows (started with {len(fake_df2)})"
    assert df2.index[-1] == fake_df2.index[-2]
    print(f"Forming-bar case: dropped the last row, {len(df2)} rows remain, last bar now {df2.index[-1]}")

    # Case 3: default `now` (no override) should use the real wall clock
    # and not blow up -- just a smoke check that the default path works.
    fake_df3 = _fake_download(pd.Timestamp.now(tz="America/New_York") - pd.Timedelta(days=1))
    with patch.object(data.yf, "download", return_value=fake_df3.copy()):
        df3 = data.fetch_bars(symbol="SPY", interval=interval, period="2d")
    assert len(df3) == len(fake_df3), "a bar from yesterday should never look 'still forming' under real now()"
    print(f"Default-now smoke check: kept all {len(df3)} rows")

    print("\nAll data assertions passed.")


if __name__ == "__main__":
    test_data()
