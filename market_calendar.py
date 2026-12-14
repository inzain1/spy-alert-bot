"""
NYSE trading calendar: full-day holidays, 13:00 ET early closes, and session
open/close times. Rule-based (no network, no extra dependency), so it works for
any year the bot or the replay harness touches.

Rules (NYSE Rule 7.2 + long-standing practice):
  - New Year's Day (Sunday -> Monday; Saturday -> NOT observed on Friday),
    MLK Day, Washington's Birthday, Good Friday, Memorial Day, Juneteenth
    (from 2022), Independence Day, Labor Day, Thanksgiving, Christmas.
    Saturday holidays are observed the Friday before, Sunday ones the Monday after.
  - Early close (13:00 ET): July 3 when July 4 falls Tue-Fri, the day after
    Thanksgiving, and Christmas Eve when it falls Mon-Thu.
  - A short list of one-off closures (storms, national days of mourning).
"""
from __future__ import annotations

import datetime as _dt

import pandas as pd

ET = "America/New_York"
OPEN_TIME = _dt.time(9, 30)
CLOSE_TIME = _dt.time(16, 0)
EARLY_CLOSE_TIME = _dt.time(13, 0)

# One-off full-day closures since 2001.
SPECIAL_CLOSURES = {
    _dt.date(2001, 9, 11), _dt.date(2001, 9, 12), _dt.date(2001, 9, 13), _dt.date(2001, 9, 14),
    _dt.date(2004, 6, 11),   # President Reagan
    _dt.date(2007, 1, 2),    # President Ford
    _dt.date(2012, 10, 29), _dt.date(2012, 10, 30),  # Hurricane Sandy
    _dt.date(2018, 12, 5),   # President G.H.W. Bush
    _dt.date(2025, 1, 9),    # President Carter
}


def _easter(year: int) -> _dt.date:
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = (h + l - 7 * m + 114) % 31 + 1
    return _dt.date(year, month, day)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> _dt.date:
    d = _dt.date(year, month, 1)
    d += _dt.timedelta(days=(weekday - d.weekday()) % 7)
    return d + _dt.timedelta(weeks=n - 1)


def _last_weekday(year: int, month: int, weekday: int) -> _dt.date:
    d = _dt.date(year, month + 1, 1) - _dt.timedelta(days=1) if month < 12 else _dt.date(year, 12, 31)
    return d - _dt.timedelta(days=(d.weekday() - weekday) % 7)


def _observed(d: _dt.date) -> _dt.date:
    if d.weekday() == 5:
        return d - _dt.timedelta(days=1)
    if d.weekday() == 6:
        return d + _dt.timedelta(days=1)
    return d


def holidays(year: int) -> dict[_dt.date, str]:
    """Full-day NYSE closures falling in `year`."""
    out: dict[_dt.date, str] = {}
    ny = _dt.date(year, 1, 1)
    if ny.weekday() == 6:
        out[ny + _dt.timedelta(days=1)] = "New Year's Day"
    elif ny.weekday() < 5:
        out[ny] = "New Year's Day"
    out[_nth_weekday(year, 1, 0, 3)] = "Martin Luther King Jr. Day"
    out[_nth_weekday(year, 2, 0, 3)] = "Washington's Birthday"
    out[_easter(year) - _dt.timedelta(days=2)] = "Good Friday"
    out[_last_weekday(year, 5, 0)] = "Memorial Day"
    if year >= 2022:
        out[_observed(_dt.date(year, 6, 19))] = "Juneteenth"
    out[_observed(_dt.date(year, 7, 4))] = "Independence Day"
    out[_nth_weekday(year, 9, 0, 1)] = "Labor Day"
    out[_nth_weekday(year, 11, 3, 4)] = "Thanksgiving Day"
    out[_observed(_dt.date(year, 12, 25))] = "Christmas Day"
    for d in SPECIAL_CLOSURES:
        if d.year == year:
            out[d] = "Special closure"
    return out


def early_closes(year: int) -> set[_dt.date]:
    """Days the NYSE closes at 13:00 ET."""
    out = set()
    july4 = _dt.date(year, 7, 4)
    if 1 <= july4.weekday() <= 4:  # Tue-Fri
        out.add(_dt.date(year, 7, 3))
    out.add(_nth_weekday(year, 11, 3, 4) + _dt.timedelta(days=1))
    xmas_eve = _dt.date(year, 12, 24)
    if xmas_eve.weekday() <= 3:  # Mon-Thu
        out.add(xmas_eve)
    return out


def _as_date(d) -> _dt.date:
    if isinstance(d, pd.Timestamp):
        return (d.tz_convert(ET) if d.tzinfo else d).date()
    if isinstance(d, _dt.datetime):
        return d.date()
    return d


def is_trading_day(d) -> bool:
    d = _as_date(d)
    return d.weekday() < 5 and d not in holidays(d.year)


def is_early_close(d) -> bool:
    d = _as_date(d)
    return is_trading_day(d) and d in early_closes(d.year)


def session_bounds(d) -> tuple[pd.Timestamp, pd.Timestamp] | None:
    """(open, close) as tz-aware ET timestamps, or None if the market is shut."""
    d = _as_date(d)
    if not is_trading_day(d):
        return None
    close_t = EARLY_CLOSE_TIME if d in early_closes(d.year) else CLOSE_TIME
    return (
        pd.Timestamp(_dt.datetime.combine(d, OPEN_TIME)).tz_localize(ET),
        pd.Timestamp(_dt.datetime.combine(d, close_t)).tz_localize(ET),
    )


def previous_trading_day(d) -> _dt.date:
    """The last NYSE trading day strictly before `d`."""
    d = _as_date(d) - _dt.timedelta(days=1)
    while not is_trading_day(d):
        d -= _dt.timedelta(days=1)
    return d


def is_open(now=None, after_close_grace_minutes: float = 0) -> bool:
    """True between the session open and close (+ an optional grace period
    after the close, so the final bar can still be evaluated once it has
    finished)."""
    now = pd.Timestamp.now(tz=ET) if now is None else pd.Timestamp(now)
    now = now.tz_localize(ET) if now.tzinfo is None else now.tz_convert(ET)
    bounds = session_bounds(now)
    if bounds is None:
        return False
    open_ts, close_ts = bounds
    return open_ts <= now <= close_ts + pd.Timedelta(minutes=after_close_grace_minutes)
