"""
Dry run of the live bot over one past day (no webhook, simulated clock):

    python main.py --dry-run-at "2026-12-08 09:45"            loop mode (default workflow): one
                                                              check at each gate.check_times() time
    python main.py --dry-run-at "2026-12-08 09:45" --fast     fast mode: one daily job
    add --offline to use the local bar store instead of downloading

Data is fetched once from Yahoo (SPY 5m for the last 60 days, SPY and ^VIX
daily) and then served point-in-time by bench.sim.Feed: at each simulated
moment the bot only sees bars that had started by then. Nothing is posted:
DISCORD_WEBHOOK_URL is forced empty, so alerts.send_alert prints the message.
Needs no dev dependencies (no time-machine): the clock is passed in.
"""
from __future__ import annotations

import os

import pandas as pd

ET = "America/New_York"


def _daily(symbol):
    import yfinance as yf
    d = yf.download(symbol, interval="1d", period="1y", progress=False, auto_adjust=False, threads=False)
    if isinstance(d.columns, pd.MultiIndex):
        d.columns = d.columns.get_level_values(0)
    return d


def dry_run(at: str, fast: bool = False, offline: bool = False):
    os.environ["DISCORD_WEBHOOK_URL"] = ""
    import tempfile
    import config
    config.DISCORD_WEBHOOK_URL = ""
    tmp = tempfile.mkdtemp(prefix="spybot_dryrun_")
    config.STATE_FILE = os.path.join(tmp, "state.json")  # never touch the repo's state/log
    config.LOG_FILE = os.path.join(tmp, "alerts_log.csv")
    import yfinance
    import main
    from bench import bars as B
    from bench.sim import Feed

    start = pd.Timestamp(at, tz=ET)
    if offline:
        bars = B.update_store(refresh=False)
        daily = {"SPY": B.load_daily("SPY"), "^VIX": B.load_daily("^VIX")}
    else:
        bars = B.fetch_yahoo(period="60d")
        daily = {"SPY": _daily("SPY"), "^VIX": _daily("^VIX")}
    if start.date() not in set(bars.index.date):
        raise SystemExit(f"no 5m bars for {start.date()} in the data (Yahoo keeps 60 days)")
    feed = Feed(bars, daily=daily)
    clock = {"t": start}
    feed.now = start

    def now_fn():
        return clock["t"]

    def sleep_fn(s):
        clock["t"] = clock["t"] + pd.Timedelta(seconds=float(s))
        feed.now = clock["t"]

    real = yfinance.download
    yfinance.download = feed.yf_download
    try:
        if fast:
            print(f"=== fast-mode job starting {start}")
            main.run_day(now_fn=now_fn, sleep_fn=sleep_fn, schedule="")
        else:
            import gate
            for t in [pd.Timestamp(x) for x in gate.check_times(start.date())]:
                if t < start:
                    continue
                clock["t"] = t
                feed.now = t
                print(f"=== loop check {t.strftime('%H:%M:%S')}")
                main.run_once(now_fn=now_fn)
    finally:
        yfinance.download = real
