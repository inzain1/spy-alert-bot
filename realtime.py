"""
Real-time SPY alerts: checks every 1-minute bar during the session (9:30-16:00 ET) and
posts to Discord the moment a bullish or bearish trigger fires (rt_signals.py, the same
code the backtest rt_research.py runs).

    python realtime.py              one check: fetch today's bars, post any new alert
    python realtime.py --next-check print the Unix time of the next check, or "none"

Data: Alpaca's free market data. Today's 1-minute bars come from the free real-time IEX
feed (one exchange, so prices can differ slightly from the full market); yesterday's
high/low comes from the full-market (SIP) daily bar, which is free once 15 minutes old.
Needs repo secrets APCA_API_KEY_ID, APCA_API_SECRET_KEY and DISCORD_WEBHOOK_URL.
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import os
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import market
import market_calendar

ET = ZoneInfo("America/New_York")
SYMBOL = os.environ.get("SYMBOL", "SPY")
DATA_URL = "https://data.alpaca.markets/v2/stocks/{sym}/bars"
STATE_FILE = Path(os.environ.get("RT_STATE_FILE", ".bot_state/rt_state.json"))
LOG_FILE = Path(os.environ.get("RT_LOG_FILE", ".bot_state/rt_alerts_log.csv"))
RESULTS_FILE = Path(os.environ.get("RT_RESULTS_FILE", ".bot_state/rt_results_log.csv"))
LEVELS_FILE = Path(os.environ.get("RT_LEVELS_FILE", ".bot_state/rt_fail_log.csv"))
# A setup only counts as failed once SPY closes 0.10% past its level (about 70 cents): in the
# 2025-26 backtest a mark on any close past the level said nothing (those alerts still won half
# the time); with 0.10% the alerts that got an early red mark ended as losses 73% of the time.
FAIL_BUF = 0.001
BACKTEST_SCORE = 51.3        # the same score over all alerts in the 2025-26 backtest (rt_research.py)
CHECK_DELAY_SEC = 8          # check this long after each minute closes (bar is final by then)
STALE_BARS = 3               # never post a trigger older than this many bars (missed checks)

# 2025-26 backtest on Alpaca SPY 1-minute bars (rt_research.py): alerts per trigger, and how
# often price then moved +0.2% in the alert's direction before -0.2% (a coin flip is 50%).
HISTORY = {
    "Opening range breakout": (187, 54),
    "Opening range breakdown": (179, 49),
    "Broke above yesterday's high": (168, 47),
    "Broke below yesterday's low": (126, 56),
    "Reclaimed VWAP": (31, 47),
    "Lost VWAP": (40, 46),
    "Volume surge": (261, 55),
    "Fast move": (670, 53),
    "Exhaustion at the high": (225, 52),
    "Exhaustion at the low": (105, 53),
    "Up 0.5% from open": (87, 52),
    "Down 0.5% from open": (95, 54),
    "Up 1% from open": (23, 52),
    "Down 1% from open": (33, 50),
    "New high of the day": (360, 46),
    "New low of the day": (251, 49),
}


# ----------------------------------------------------------------------------- schedule
def check_times(day: dt.date) -> list[dt.datetime]:
    """One check per closed 1-minute bar, 9:31 .. close (ET), CHECK_DELAY_SEC after it closes."""
    if not market_calendar.is_trading_day(day):
        return []
    close = market_calendar.EARLY_CLOSE_TIME if market_calendar.is_early_close(day) else market_calendar.CLOSE_TIME
    t = dt.datetime.combine(day, dt.time(9, 31), tzinfo=ET)
    end = dt.datetime.combine(day, close, tzinfo=ET)
    out = []
    while t <= end:
        out.append(t + dt.timedelta(seconds=CHECK_DELAY_SEC))
        t += dt.timedelta(minutes=1)
    return out


def next_check(now: dt.datetime) -> dt.datetime | None:
    now = now.astimezone(ET)
    for t in check_times(now.date()):
        if t > now:
            return t
    return None


# ----------------------------------------------------------------------------- data
def _headers() -> dict:
    return {"APCA-API-KEY-ID": os.environ.get("APCA_API_KEY_ID", ""),
            "APCA-API-SECRET-KEY": os.environ.get("APCA_API_SECRET_KEY", "")}


def _get_bars(params: dict) -> list[dict]:
    import requests
    rows, params = [], dict(params, limit=10000, adjustment="raw", sort="asc")
    while True:
        r = requests.get(DATA_URL.format(sym=SYMBOL), headers=_headers(), params=params, timeout=20)
        r.raise_for_status()
        j = r.json()
        rows += j.get("bars") or []
        if not j.get("next_page_token"):
            return rows
        params["page_token"] = j["next_page_token"]


def fetch_today(day: dt.date):
    """Today's regular-session 1-minute bars (IEX), on a full minute grid from 9:30."""
    import pandas as pd
    start = dt.datetime.combine(day, dt.time(9, 30), tzinfo=ET)
    rows = _get_bars({"timeframe": "1Min", "start": start.isoformat(), "feed": "iex"})
    if not rows:
        return None
    df = pd.DataFrame(rows)
    df["t"] = pd.to_datetime(df.t, utc=True).dt.tz_convert(ET)
    df = df.drop_duplicates("t").set_index("t").sort_index()[["o", "h", "l", "c", "v"]]
    df = df[(df.index >= start) & (df.index < dt.datetime.combine(day, dt.time(16, 0), tzinfo=ET))]
    if df.empty:
        return None
    # IEX can have minutes with no trade: fill them flat at the last close with zero volume,
    # so bar i is always "i minutes after 9:30" as in the backtest.
    grid = pd.date_range(start, df.index[-1], freq="1min")
    df = df.reindex(grid)
    df["c"] = df["c"].ffill()
    for k in ("o", "h", "l"):
        df[k] = df[k].fillna(df["c"])
    df["v"] = df["v"].fillna(0)
    return df.dropna()


def fetch_prev_day(day: dt.date) -> dict | None:
    """Yesterday's full-market (SIP) high and low; IEX if SIP is refused.

    The end must be an explicit timestamp before today: with a bare date as the end, Alpaca
    reads it as reaching into today, and the free plan refuses recent SIP data with 403
    (that crashed every check on 15 Dec 2026)."""
    prev = market_calendar.previous_trading_day(day)
    params = {"timeframe": "1Day", "start": f"{prev.isoformat()}T00:00:00Z",
              "end": f"{prev.isoformat()}T23:59:00Z"}
    for feed in ("sip", "iex"):
        try:
            rows = _get_bars(dict(params, feed=feed))
        except Exception as e:                               # noqa: BLE001 - try the next feed
            print(f"[rt] yesterday's bar ({feed}) failed: {e}")
            continue
        for b in rows:
            if b["t"][:10] == prev.isoformat():
                return {"h": float(b["h"]), "l": float(b["l"]), "date": prev.isoformat(), "feed": feed}
    return None


# ----------------------------------------------------------------------------- state / log
def load_state(day: dt.date) -> dict:
    try:
        s = json.loads(STATE_FILE.read_text())
    except (OSError, ValueError):
        s = {}
    if s.get("day") != day.isoformat():
        s = {"day": day.isoformat(), "sent": [], "prev": None, "warned": False,
             "open": [], "done": [], "summary_sent": False}
    s.setdefault("open", []); s.setdefault("done", []); s.setdefault("summary_sent", False)
    return s


def save_state(s: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(s))
    os.replace(tmp, STATE_FILE)


def log_alert(row: dict, path: Path | None = None) -> None:
    path = path or LOG_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with path.open("a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(row))
        if new:
            w.writeheader()
        w.writerow(row)


# ----------------------------------------------------------------------------- live score
RESULT_NAME = {1.0: "win", 0.0: "loss", 0.5: "flat"}
RESULT_ICON = {"win": "✅", "loss": "❌", "flat": "➖"}


def score(results: list[str]) -> float | None:
    """Same formula as the backtest: a win counts 1, a flat 0.5, a loss 0."""
    if not results:
        return None
    return (results.count("win") + 0.5 * results.count("flat")) / len(results) * 100


def all_results() -> list[str]:
    try:
        with RESULTS_FILE.open(newline="") as f:
            return [r["result"] for r in csv.DictReader(f)]
    except OSError:
        return []


def update_results(s: dict, g, final: bool) -> None:
    """Score each open alert of today once its move is decided (or at the close)."""
    import rt_signals
    still = []
    for a in s["open"]:
        r = rt_signals.resolve(g, a["i"], a["d"], final=final)
        if r is None or r != r:          # undecided, or no bar after the alert (NaN) before the close
            if final:
                r = 0.5
            else:
                still.append(a); continue
        res = RESULT_NAME[r]
        s["done"].append(res)
        log_alert({"time_et": a["time_et"], "kind": a["kind"], "direction": a["direction"], "result": res},
                  RESULTS_FILE)
        print(f"[rt] result {a['kind']} {a['direction']} at {a['time_et']}: {res}")
    s["open"] = still
    save_state(s)


def summary_message(s: dict) -> dict:
    d = s["done"]
    total = all_results()
    live = score(total)
    lines = [f"📊 **SPY bot today:** {len(d)} alert{'s' if len(d) != 1 else ''}: "
             f"✅ {d.count('win')} went the right way, ❌ {d.count('loss')} against, "
             f"➖ {d.count('flat')} no clear move."]
    if live is not None:
        lines.append(f"Live score so far: **{live:.0f}%** over {len(total)} alerts "
                     f"(backtest {BACKTEST_SCORE}%, coin flip 50%).")
    lines.append("Right way = +0.2% in the alert's direction before 0.2% against, within 60 minutes.")
    return {"content": "\n".join(lines)}


# ----------------------------------------------------------------------------- message
def describe(kind: str, g, i: int, prev: dict | None, p: dict) -> str:
    import numpy as np
    c = g["c"].to_numpy()
    if kind.startswith("Opening range"):
        hi, lo = g["h"].iloc[:p["or_min"]].max(), g["l"].iloc[:p["or_min"]].min()
        lvl = hi if "breakout" in kind else lo
        side = "above" if "breakout" in kind else "below"
        return f"Closed {side} the first {p['or_min']} minutes' {'high' if side == 'above' else 'low'} ({lvl:.2f})."
    if kind.startswith("Broke") and prev:
        return (f"Closed above yesterday's high ({prev['h']:.2f})." if "above" in kind
                else f"Closed below yesterday's low ({prev['l']:.2f}).")
    if "VWAP" in kind:
        tp = (g["h"] + g["l"] + g["c"]) / 3
        vw = float((tp * g["v"]).iloc[:i + 1].sum() / max(g["v"].iloc[:i + 1].sum(), 1))
        return (f"Back above VWAP ({vw:.2f}) after {p['vwap_hold']}+ minutes below it." if "Reclaimed" in kind
                else f"Dropped below VWAP ({vw:.2f}) after {p['vwap_hold']}+ minutes above it.")
    if kind == "Volume surge":
        v = g["v"].to_numpy()
        ratio = v[i] / max(v[i - 20:i].mean(), 1)
        ch = (c[i] / g["o"].iat[i] - 1) * 100
        return f"1-minute volume {ratio:.1f}x the last 20 minutes' average, price {ch:+.2f}% in that minute."
    if kind.startswith("Exhaustion"):
        k = p.get("exh_look", 10)
        v = g["v"].to_numpy()
        fade = v[i - k:i].mean() / max(v[i - k - 20:i - k].mean(), 1) * 100
        if "high" in kind:
            return (f"New high of the day {g['h'].iloc[:i].max():.2f}, volume faded to {fade:.0f}% of normal "
                    f"over the last {k} minutes, then this bar closed below the last two bars' lows.")
        return (f"New low of the day {g['l'].iloc[:i].min():.2f}, volume faded to {fade:.0f}% of normal "
                f"over the last {k} minutes, then this bar closed above the last two bars' highs.")
    if "from open" in kind:
        return f"SPY is {(c[i] / g['o'].iat[0] - 1) * 100:+.2f}% from today's open ({g['o'].iat[0]:.2f})."
    if kind.startswith("New "):
        old = g["l"].iloc[:i] if "low" in kind else g["h"].iloc[:i]
        j = int(old.values.argmin() if "low" in kind else old.values.argmax())
        return (f"Closed {'below' if 'low' in kind else 'above'} the day's {'low' if 'low' in kind else 'high'} "
                f"of {old.iat[j]:.2f}, set at {(g.index[j] + dt.timedelta(minutes=1)).strftime('%H:%M')} ET.")
    if kind == "Fast move":
        return f"SPY moved {(c[i] / c[i - 5] - 1) * 100:+.2f}% in the last 5 minutes."
    return kind


def fail_level(kind: str, d: int, g, i: int, prev: dict | None, p: dict) -> tuple[float, str] | None:
    """The price at which the setup behind this alert is wrong (where traders usually get out)."""
    h, l = g["h"].to_numpy(), g["l"].to_numpy()
    bull = d > 0
    if kind.startswith("Opening range"):
        lvl = h[:p["or_min"]].max() if bull else l[:p["or_min"]].min()
        return lvl, f"{'the opening range high' if bull else 'the opening range low'}"
    if kind.startswith("Broke") and prev:
        return (prev["h"], "yesterday's high") if bull else (prev["l"], "yesterday's low")
    if "VWAP" in kind:
        tp = (g["h"] + g["l"] + g["c"]) / 3
        vw = float((tp * g["v"]).iloc[:i + 1].sum() / max(g["v"].iloc[:i + 1].sum(), 1))
        return vw, "VWAP"
    if kind in ("Volume surge", "Fast move"):
        return (l[i], "this bar's low") if bull else (h[i], "this bar's high")
    if kind.startswith("Exhaustion"):
        return (l[:i + 1].min(), "today's low") if bull else (h[:i + 1].max(), "today's high")
    if "from open" in kind:
        lvl = float(kind.split()[1].rstrip("%")) / 100
        o0 = g["o"].iat[0]
        return (o0 * (1 + lvl), f"{lvl * 100:g}% above the open") if bull else (o0 * (1 - lvl), f"{lvl * 100:g}% below the open")
    if kind.startswith("New "):
        return (h[:i].max(), "the old high") if bull else (l[:i].min(), "the old low")
    return None


def fail_threshold(kind: str, d: int, g, i: int, prev, p) -> tuple[float, float, str] | None:
    """(close that marks the setup as failed, the level itself, what the level is)."""
    f = fail_level(kind, d, g, i, prev, p)
    if f is None:
        return None
    lvl, what = float(f[0]), f[1]
    return (lvl * (1 - FAIL_BUF) if d > 0 else lvl * (1 + FAIL_BUF)), lvl, what


def fail_text(kind: str, d: int, g, i: int, prev, p) -> str | None:
    f = fail_threshold(kind, d, g, i, prev, p)
    if f is None:
        return None
    thr, lvl, what = f
    return f"SPY closes {'below' if d > 0 else 'above'} {thr:.2f} (0.1% past {what}, {lvl:.2f})."


def update_levels(s: dict, g, prev, p: dict) -> None:
    """For each of today's alerts, log its "fails if" close once, then log once when SPY closes
    past it (the dashboard turns the alert's row red). Reads today's alerts from the alert log, so
    alerts sent before a restart are covered too."""
    try:
        with LOG_FILE.open(newline="") as f:
            rows = list(csv.DictReader(f))
    except OSError:
        return
    s.setdefault("fl_set", []); s.setdefault("fl_failed", [])
    idx = {(t + dt.timedelta(minutes=1)).isoformat(): n for n, t in enumerate(g.index)}
    c = g["c"].to_numpy()
    changed = False
    for r in rows:
        i = idx.get(r.get("time_et", ""))
        if i is None:
            continue                                     # another day's alert
        d = 1 if r.get("direction") == "bullish" else -1
        f = fail_threshold(r["kind"], d, g, i, prev, p)
        if f is None:
            continue
        thr = f[0]
        side = "below" if d > 0 else "above"
        k = f"{r['time_et']}|{r['kind']}|{r['direction']}"
        base = {"time_et": r["time_et"], "kind": r["kind"], "direction": r["direction"],
                "side": side, "level": f"{thr:.2f}", "by": "close"}
        if k not in s["fl_set"]:
            log_alert({**base, "event": "set", "at_et": ""}, LEVELS_FILE)
            s["fl_set"].append(k); changed = True
        if k in s["fl_failed"]:
            continue
        for j in range(i + 1, len(g)):
            if (c[j] < thr) if d > 0 else (c[j] > thr):
                at = (g.index[j] + dt.timedelta(minutes=1)).isoformat()
                log_alert({**base, "event": "failed", "at_et": at}, LEVELS_FILE)
                s["fl_failed"].append(k); changed = True
                print(f"[rt] setup failed: {r['kind']} {r['direction']} at {r['time_et']} ({side} {thr:.2f} at {at})")
                break
    if changed:
        save_state(s)


def build_embed(kind: str, d: int, g, i: int, prev, p, market_line: str | None = None) -> dict:
    bull = d > 0
    t = g.index[i] + dt.timedelta(minutes=1)        # the bar's close time
    price = float(g["c"].iat[i])
    day_ch = (price / float(g["o"].iat[0]) - 1) * 100
    n, rate = HISTORY.get(kind, (0, 50))
    return {
        "title": f"{'🟢 Bullish' if bull else '🔴 Bearish'} | {kind} | {SYMBOL} {price:.2f}",
        "color": 0x2ECC71 if bull else 0xE74C3C,
        "fields": [
            {"name": "What happened", "value": describe(kind, g, i, prev, p), "inline": False},
            *([{"name": "Setup fails if", "value": fail_text(kind, d, g, i, prev, p), "inline": False}]
              if fail_text(kind, d, g, i, prev, p) else []),
            {"name": "Time (ET)", "value": t.strftime("%H:%M"), "inline": True},
            {"name": "From today's open", "value": f"{day_ch:+.2f}%", "inline": True},
            *([{"name": "Market", "value": market_line, "inline": False}] if market_line else []),
            {"name": "Track record (2025-26 backtest)",
             "value": f"After this trigger, SPY moved 0.2% {'up' if bull else 'down'} before it moved 0.2% the other way "
                      f"**{rate}%** of the time ({n} alerts). A coin flip is 50%.", "inline": False},
        ],
        "footer": {"text": "Real-time IEX data (one exchange). Describes a move as it happens; "
                           "it does not predict it. Not financial advice."},
    }


def post(payload: dict) -> bool:
    import requests
    url = os.environ.get("DISCORD_WEBHOOK_URL", "")
    if not url:
        print("[rt] DISCORD_WEBHOOK_URL not set -- printing instead:", json.dumps(payload)[:300])
        return False
    r = requests.post(url, json=payload, timeout=10)
    return 200 <= r.status_code < 300


# ----------------------------------------------------------------------------- market picture
MARKET_EVERY = int(os.environ.get("RT_MARKET_EVERY", "30"))    # minutes between silent market updates
MARKET_FROM, MARKET_TO = dt.time(10, 0), dt.time(15, 30)


def market_changes() -> dict:
    """{symbol: (price, % change)} for SPY, the biggest SPY stocks and the sector ETFs; {} on any error."""
    try:
        return market.changes(market.fetch_snapshots())
    except Exception as e:                                   # noqa: BLE001 - the market picture is an extra
        print(f"::warning::market snapshot unavailable: {e}")
        return {}


def market_update(s: dict, now: dt.datetime, final: bool) -> None:
    """Post the silent market update once per slot (10:00, 10:30, ... 15:30 ET)."""
    if final or not (MARKET_FROM <= now.time() <= dt.time(MARKET_TO.hour, MARKET_TO.minute, 59)):
        return
    if now.minute % MARKET_EVERY >= 5:                       # only within 5 minutes of the slot
        return
    slot = f"{now.hour:02d}:{now.minute - now.minute % MARKET_EVERY:02d}"
    s.setdefault("mkt_sent", [])
    if slot in s["mkt_sent"]:
        return
    s["mkt_sent"].append(slot); save_state(s)               # recorded first: never sent twice
    ch = market_changes()
    payload = market.update_payload(ch, slot, s.get("mkt_last"))
    if payload is None:
        return
    post(payload)
    s["mkt_last"] = {k: v[1] for k, v in ch.items()}; save_state(s)
    print(f"[rt] market update {slot}")


# ----------------------------------------------------------------------------- one check
def run_once(now: dt.datetime | None = None) -> int:
    import rt_signals
    now = (now or dt.datetime.now(dt.timezone.utc)).astimezone(ET)
    day = now.date()
    if not market_calendar.is_trading_day(day):
        print("[rt] market closed today"); return 0
    s = load_state(day)
    if not (os.environ.get("APCA_API_KEY_ID") and os.environ.get("APCA_API_SECRET_KEY")):
        print("::error::APCA_API_KEY_ID / APCA_API_SECRET_KEY repo secrets are missing")
        if not s["warned"]:
            s["warned"] = True; save_state(s)
            post({"content": "⚠️ SPY bot: the Alpaca key is missing from the GitHub repo secrets, "
                             "so real-time alerts are off today."})
        return 0
    try:
        g = fetch_today(day)
    except Exception as e:                                   # noqa: BLE001 - reported, never fatal
        code = getattr(getattr(e, "response", None), "status_code", None)
        print(f"::error::Alpaca request failed: {e}")
        if code in (401, 403) and not s.get("warned_auth"):
            s["warned_auth"] = True; save_state(s)
            post({"content": "⚠️ SPY bot: Alpaca rejected the API key (check the APCA_API_KEY_ID / "
                             "APCA_API_SECRET_KEY repo secrets), so real-time alerts are off today."})
        return 0
    if g is None:
        print("[rt] no bars yet"); return 0
    g = g[g.index + dt.timedelta(minutes=1) <= now]          # closed bars only
    if len(g) < 2:
        return 0
    close = market_calendar.EARLY_CLOSE_TIME if market_calendar.is_early_close(day) else market_calendar.CLOSE_TIME
    final = now >= dt.datetime.combine(day, close, tzinfo=ET)
    if s["prev"] is None:
        try:
            s["prev"] = fetch_prev_day(day); save_state(s)
        except Exception as e:                               # noqa: BLE001 - other triggers still run
            print(f"::warning::yesterday's high/low unavailable: {e}")
    p = rt_signals.DEFAULT
    last = len(g) - 1
    sent = 0
    mline = False                                            # fetched once, only when an alert goes out
    for i, d, kind in rt_signals.combine(rt_signals.triggers(g, s["prev"], p), p):
        key = f"{i}|{d}|{kind}"
        if key in s["sent"]:
            continue
        s["sent"].append(key); save_state(s)                 # recorded BEFORE posting: never sent twice
        if last - i > STALE_BARS:
            print(f"[rt] skipped stale {kind} at bar {i} (now bar {last})")
            continue
        if mline is False:
            mline = market.market_line(market_changes())
        ok = post({"embeds": [build_embed(kind, d, g, i, s["prev"], p, mline)]})
        price = float(g["c"].iat[i])
        time_et = (g.index[i] + dt.timedelta(minutes=1)).isoformat()
        s["open"].append({"i": i, "d": d, "kind": kind, "time_et": time_et,
                          "direction": "bullish" if d > 0 else "bearish"}); save_state(s)
        log_alert({"time_et": time_et, "kind": kind,
                   "direction": "bullish" if d > 0 else "bearish", "price": f"{price:.2f}",
                   "discord_ok": ok})
        print(f"[rt] sent {kind} {'bullish' if d > 0 else 'bearish'} @ {price:.2f} (discord_ok={ok})")
        sent += 1
    try:
        update_levels(s, g, s["prev"], p)
    except Exception as e:                                   # noqa: BLE001 - the page extra must never stop alerts
        print(f"::warning::fail-level tracking skipped: {e}")
    update_results(s, g, final)
    try:
        market_update(s, now, final)
    except Exception as e:                                   # noqa: BLE001 - never stops alerts
        print(f"::warning::market update skipped: {e}")
    if final and not s["summary_sent"] and s["done"]:
        s["summary_sent"] = True; save_state(s)
        post(summary_message(s))
    return sent


def run_once_safe() -> None:
    """run_once, but a crash posts one Discord warning a day instead of failing silently."""
    try:
        run_once()
    except Exception as e:                                   # noqa: BLE001
        import traceback
        traceback.print_exc()
        day = dt.datetime.now(dt.timezone.utc).astimezone(ET).date()
        s = load_state(day)
        if not s.get("warned_crash"):
            s["warned_crash"] = True; save_state(s)
            post({"content": f"⚠️ SPY bot: a check failed ({type(e).__name__}: {str(e)[:150]}). "
                             "Alerts may be missing until it is fixed."})
        raise


if __name__ == "__main__":
    if "--next-check" in sys.argv:
        t = next_check(dt.datetime.now(dt.timezone.utc))
        print("none" if t is None else int(t.timestamp()))
    else:
        run_once_safe()
