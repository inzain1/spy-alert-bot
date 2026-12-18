"""Whole-market picture for the SPY bot: the biggest SPY stocks and the sector ETFs.

Uses the same free, real-time Alpaca IEX feed as the alerts (one request for all symbols).
Change % = last IEX trade vs yesterday's IEX close, so it can differ slightly from a
consolidated quote.
"""
from __future__ import annotations

import os

SNAP_URL = "https://data.alpaca.markets/v2/stocks/snapshots"
BIG = ["NVDA", "AAPL", "MSFT", "AMZN", "GOOGL", "META", "AVGO", "TSLA", "BRK.B", "JPM"]
SECTORS = {
    "XLK": "Tech", "SMH": "Chips", "IGV": "Software", "XLF": "Financials", "XLV": "Healthcare",
    "XLE": "Energy", "XLY": "Consumer", "XLP": "Staples", "XLI": "Industrials",
    "XLC": "Communication", "XLU": "Utilities", "XLB": "Materials", "XLRE": "Real estate",
}
# the 11 sectors that cover the whole S&P 500 (chips and software are slices of tech)
CORE = ["XLK", "XLF", "XLV", "XLE", "XLY", "XLP", "XLI", "XLC", "XLU", "XLB", "XLRE"]
SILENT = 4096          # Discord SUPPRESS_NOTIFICATIONS: shows in the channel, no phone ping


def fetch_snapshots(symbols: list[str] | None = None) -> dict:
    import requests
    syms = symbols or ["SPY", *BIG, *SECTORS]
    r = requests.get(SNAP_URL, params={"symbols": ",".join(syms), "feed": "iex"},
                     headers={"APCA-API-KEY-ID": os.environ.get("APCA_API_KEY_ID", ""),
                              "APCA-API-SECRET-KEY": os.environ.get("APCA_API_SECRET_KEY", "")},
                     timeout=10)
    r.raise_for_status()
    return r.json()


def changes(snaps: dict) -> dict[str, tuple[float, float]]:
    """symbol -> (last price, % change since yesterday's close)."""
    out = {}
    for sym, s in (snaps or {}).items():
        try:
            last = (s.get("latestTrade") or {}).get("p") or (s.get("minuteBar") or {}).get("c")
            prev = (s.get("prevDailyBar") or {}).get("c")
            if last and prev:
                out[sym] = (float(last), (float(last) / float(prev) - 1) * 100)
        except (TypeError, ValueError, AttributeError):
            continue
    return out


def _pct(x: float) -> str:
    return f"{x:+.1f}%".replace("-", "−")


def tone(ch: dict) -> str:
    core = [ch[s][1] for s in CORE if s in ch]
    if not core:
        return "No sector data"
    up = sum(c > 0 for c in core)
    n = len(core)
    if up >= n - 2:
        return f"Broad rally: {up} of {n} sectors up"
    if up <= 2:
        return f"Broad selling: {n - up} of {n} sectors down"
    return f"Mixed (rotation): {up} of {n} sectors up"


def market_line(ch: dict) -> str | None:
    """One line for an alert, e.g. 'Big 10: 9 green · Chips +0.9% · Software +2.1% · 11 of 11 sectors up'."""
    big = [ch[s][1] for s in BIG if s in ch]
    if not big:
        return None
    parts = [f"Biggest SPY stocks: {sum(c > 0 for c in big)} of {len(big)} green"]
    for sym in ("SMH", "IGV"):
        if sym in ch:
            parts.append(f"{SECTORS[sym]} {_pct(ch[sym][1])}")
    core = [ch[s][1] for s in CORE if s in ch]
    if core:
        parts.append(f"{sum(c > 0 for c in core)} of {len(core)} sectors up")
    return " · ".join(parts)


def since_last(ch: dict, last: dict | None) -> str | None:
    """What changed since the previous update (last = {symbol: % change at that update})."""
    if not last or "SPY" not in ch or "SPY" not in last:
        return None
    lines = [f"SPY {_pct(ch['SPY'][1] - last['SPY'])} in the last half hour"]
    moved = sorted(((SECTORS[s], ch[s][1] - last[s]) for s in SECTORS if s in ch and s in last),
                   key=lambda x: -abs(x[1]))[:3]
    moved = [(n, d) for n, d in moved if abs(d) >= 0.1]
    if moved:
        lines.append("Biggest sector moves: " + ", ".join(f"{n} {_pct(d)}" for n, d in moved))
    now_g = sum(ch[s][1] > 0 for s in BIG if s in ch)
    was_g = sum(last[s] > 0 for s in BIG if s in last)
    if now_g != was_g:
        lines.append(f"Biggest stocks green: {now_g} (was {was_g})")
    return "\n".join(lines)


def update_payload(ch: dict, slot: str, last: dict | None = None) -> dict | None:
    """The silent half-hourly market update."""
    if "SPY" not in ch or not any(s in ch for s in BIG):
        return None
    spy, spy_ch = ch["SPY"]
    big = sorted(((s, ch[s][1]) for s in BIG if s in ch), key=lambda x: -x[1])
    sec = sorted(((SECTORS[s], ch[s][1]) for s in SECTORS if s in ch), key=lambda x: -x[1])
    fields = [
        {"name": "Overall", "value": tone(ch), "inline": False},
        {"name": "Biggest SPY stocks",
         "value": ", ".join(f"{s.replace('BRK.B', 'BRK')} {_pct(c)}" for s, c in big), "inline": False},
        {"name": "Strongest sectors", "value": ", ".join(f"{n} {_pct(c)}" for n, c in sec[:3]), "inline": True},
        {"name": "Weakest sectors", "value": ", ".join(f"{n} {_pct(c)}" for n, c in sec[-3:][::-1]), "inline": True},
    ]
    since = since_last(ch, last)
    if since:
        fields.insert(1, {"name": "Since the last update", "value": since, "inline": False})
    return {
        "flags": SILENT,
        "embeds": [{
            "title": f"📊 Market check {slot} ET | SPY {spy:.2f} ({_pct(spy_ch)})",
            "color": 0x2ECC71 if spy_ch >= 0 else 0xE74C3C,
            "fields": fields,
            "footer": {"text": "Silent update every 30 minutes. Changes since yesterday's close, "
                               "real-time IEX data. Not financial advice."},
        }],
    }
