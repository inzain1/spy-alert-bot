"""
Check schedule for the self-restarting loop workflow (.github/workflows/spy_bot.yml).

    python3 gate.py --next-check   prints the Unix time of the next useful check, or "none"
                                   when no check can alert any more today (weekend, NYSE
                                   holiday, after the last decision, after a half day's close)

The loop runs `python main.py` (the budget-mode one-shot check, main.run_once) at each time
this returns: CHECK_OFFSETS seconds after every 5-minute bar close from FIRST_DECISION_ET
to LAST_ALERT_TIME_ET (10:00..15:30 ET), only while the session is open. Two checks per bar:
Yahoo's 5-minute data runs ~20 s behind (DATA.md), so the first check waits 20 s for the bar to
be complete; a check that finds the bar missing leaves it undecided and the second check (+50 s)
decides it. Already-decided bars are skipped by main's state ("evaluated"), so the retry never
repeats an alert. (Not verified: whether Yahoo's row for a bar is final 20 s after it closes.)

Runs on the runner's own python3 before anything is installed (standard library only;
market_calendar imports pandas at the top, so a stand-in module is used when pandas is
missing: is_trading_day()/early_closes() are pure datetime code).
"""
from __future__ import annotations

import datetime as dt
import sys
import types

ET_NAME = "America/New_York"
FIRST_DECISION = dt.time(10, 0)     # config.FIRST_DECISION_ET
LAST_DECISION = dt.time(15, 30)     # config.LAST_ALERT_TIME_ET
CHECK_OFFSETS = (20, 50)            # seconds after each 5-minute bar close

try:  # pragma: no cover - depends on the interpreter
    import pandas  # noqa: F401
except ImportError:  # bare runner python3: market_calendar only needs pd.Timestamp for isinstance()
    sys.modules["pandas"] = types.SimpleNamespace(Timestamp=type("_NoPandasTimestamp", (), {}))

import market_calendar  # noqa: E402


def check_times(day: dt.date) -> list[dt.datetime]:
    """All check times (tz-aware ET) for one calendar day; [] if the NYSE is shut."""
    from zoneinfo import ZoneInfo
    if not market_calendar.is_trading_day(day):
        return []
    z = ZoneInfo(ET_NAME)
    close = market_calendar.EARLY_CLOSE_TIME if day in market_calendar.early_closes(day.year) \
        else market_calendar.CLOSE_TIME
    c = dt.datetime.combine(day, FIRST_DECISION, tzinfo=z)
    last = dt.datetime.combine(day, LAST_DECISION, tzinfo=z)
    close_at = dt.datetime.combine(day, close, tzinfo=z)
    out = []
    while c <= last and c < close_at:
        out += [c + dt.timedelta(seconds=s) for s in CHECK_OFFSETS if c + dt.timedelta(seconds=s) < close_at]
        c += dt.timedelta(minutes=5)
    return out


def next_check(now: dt.datetime) -> dt.datetime | None:
    """The first check time strictly after `now` (tz-aware) on now's ET date, else None."""
    from zoneinfo import ZoneInfo
    now = now.astimezone(ZoneInfo(ET_NAME))
    return next((t for t in check_times(now.date()) if t > now), None)


def main(argv: list[str]) -> int:
    if "--next-check" in argv:
        t = next_check(dt.datetime.now(dt.timezone.utc))
        print("none" if t is None else int(t.timestamp()))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
