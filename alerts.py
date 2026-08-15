"""
Discord delivery via a plain webhook -- no bot process, no hosting,
just a POST request. Create one in Discord under
Server Settings -> Integrations -> Webhooks, and set the URL as
DISCORD_WEBHOOK_URL (see config.py / README).
"""
import requests

import config
from signals import Signal

_COLOR_BULLISH = 0x2ECC71  # green
_COLOR_BEARISH = 0xE74C3C  # red

_KIND_LABEL = {
    "bounce": "Reaction at zone",
    "breakout": "Breakout",
    "trend": "Trend continuation",
}


def format_embed(signal: Signal, option_note: str) -> dict:
    direction_word = "Bullish" if signal.direction == "bullish" else "Bearish"
    title = f"{direction_word} {_KIND_LABEL.get(signal.kind, signal.kind)} - {config.SYMBOL}"

    fields = [
        {"name": "Price", "value": f"{signal.price:.2f}", "inline": True},
        {"name": "Time (ET)", "value": str(signal.timestamp)[:19], "inline": True},
    ]
    if signal.zone is not None:
        fields.append({
            "name": "Zone",
            "value": f"{signal.zone.label()} @ {signal.zone.level:.2f}",
            "inline": True,
        })

    fields.append({"name": "Why it fired", "value": "\n".join(f"- {r}" for r in signal.reasons), "inline": False})
    fields.append({"name": "Heuristic only, not advice", "value": option_note, "inline": False})

    return {
        "title": title,
        "color": _COLOR_BULLISH if signal.direction == "bullish" else _COLOR_BEARISH,
        "fields": fields,
        "footer": {"text": "Rule-based signal from free intraday price data. Not financial advice. Verify before acting."},
    }


def option_leg_note(signal: Signal) -> str:
    """A plain-English, non-prescriptive note about the directional bias --
    deliberately does NOT pick a strike/expiry, since that needs real
    options chain + IV data this bot doesn't have (see README 'Upgrading
    the data feed'). Treat this as a bias flag, not a trade ticket."""
    if signal.direction == "bullish":
        return "Bias: calls / long delta. Confirm against the option chain (spread, IV, OI) before entering."
    return "Bias: puts / short delta. Confirm against the option chain (spread, IV, OI) before entering."


def send_alert(signal: Signal) -> bool:
    if not config.DISCORD_WEBHOOK_URL:
        print("[alerts] DISCORD_WEBHOOK_URL not set -- skipping send. Signal was:", signal)
        return False

    embed = format_embed(signal, option_leg_note(signal))
    resp = requests.post(config.DISCORD_WEBHOOK_URL, json={"embeds": [embed]}, timeout=10)
    if resp.status_code >= 300:
        print(f"[alerts] Discord webhook returned {resp.status_code}: {resp.text[:200]}")
        return False
    return True
