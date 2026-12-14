"""
Discord delivery via a plain webhook -- no bot process, no hosting,
just a POST request. Create one in Discord under
Server Settings -> Integrations -> Webhooks, and set the URL as
DISCORD_WEBHOOK_URL (see config.py / README).
"""
import json
import os

import pandas as pd
import requests

import config
from data import interval_minutes
from signals import Signal, conviction_tier

_COLOR_BULLISH = 0x2ECC71  # green
_COLOR_BEARISH = 0xE74C3C  # red
_COLOR_UNDECIDED = 0x95A5A6  # gray

_KIND_LABEL = {
    "bounce": "Reaction at zone",
    "breakout": "Breakout",
    "trend": "Trend continuation",
}

# Written by backtest.py and committed back to the repo -- see that file
# for the schema. Read fresh on every alert rather than cached, since a
# new backtest run may have updated it since this process started.
_BACKTEST_STATS_FILE = "backtest_stats.json"


def _load_backtest_stats() -> dict | None:
    if not os.path.exists(_BACKTEST_STATS_FILE):
        return None
    try:
        with open(_BACKTEST_STATS_FILE) as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return None


def backtest_context_line(signal: Signal) -> str:
    """Plain-English summary of how signals in THIS exact conviction tier
    have performed historically, pulled from the most recent backtest.py
    run. This is what keeps the live alerts honest -- the Discord message
    carries its own track record instead of you having to go check a
    spreadsheet.

    Segmented by conviction tier (not just kind/direction) so a high-
    conviction alert is judged against high-conviction history, not diluted
    by every barely-qualifying low-conviction one of the same kind -- see
    backtest.build_stats_summary() for how the "tiers" breakdown is built."""
    stats = _load_backtest_stats()
    if not stats:
        return "No backtest run yet. Run backtest.py (see README) to start tracking this signal's track record."

    entry = stats.get("by_signal", {}).get(f"{signal.kind}_{signal.direction}")
    if not entry:
        return "No backtest history yet for this specific signal type."

    min_n = stats.get("min_sample_for_display", 10)
    tier = conviction_tier(signal.conviction)
    tier_label = _conviction_label(signal.conviction).lower()
    tier_entry = entry.get("tiers", {}).get(tier)

    if not tier_entry or tier_entry["decided"] < min_n:
        got = tier_entry["decided"] if tier_entry else 0
        overall_note = ""
        if entry["decided"] >= min_n:
            overall_note = f" (all conviction levels combined: {entry['win_rate']}% over {entry['decided']} signals.)"
        return (
            f"Only {got} decided {tier_label}-conviction signals so far -- too few to trust a win rate yet."
            f"{overall_note}"
        )

    generated = (stats.get("generated_at") or "unknown date")[:10]
    period = stats.get("period", "?")
    target_stop = stats.get("target_stop_atr_mult", "?")
    return (
        f"{tier_entry['win_rate']}% win rate over {tier_entry['decided']} decided {tier_label}-conviction signals "
        f"(last {period}, backtested {generated}). Target/stop = {target_stop} ATR "
        f"each way -- 50% is breakeven at that ratio."
    )


def _conviction_label(score: int) -> str:
    """Rough banding for signal.conviction (0-10, see signals._score_conviction
    and signals.conviction_tier). High = clean, well-confirmed technical
    setup. Low = the rules barely cleared their thresholds -- still a valid
    signal, just a weaker one."""
    return {"high": "High", "medium": "Medium", "low": "Low"}[conviction_tier(score)]


def filter_verdict(signal: Signal) -> tuple[str, str]:
    """Combines the backtested win rate for THIS SIGNAL'S OWN CONVICTION
    TIER with its conviction score into a single PASS / FAIL / UNDECIDED
    read, using the thresholds in config.py (FILTER_MIN_WIN_RATE,
    FILTER_MIN_CONVICTION). This exists to speed up triage -- it is a
    starting-point filter, not a validated edge. Both thresholds are
    reasonable defaults, not numbers proven to separate winners from
    losers yet; tune them in config.py as live results accumulate.

    Segmented by conviction tier (see backtest.build_stats_summary): a
    blanket win rate for every trend/bullish alert regardless of how
    strong that particular alert looked gave low- and high-conviction
    alerts of the same kind an identical grade, which defeated the point
    of scoring conviction at all. Each alert is now judged against its own
    tier's actual track record -- expect more UNDECIDED verdicts at first,
    since splitting one bucket into three means each needs its own history
    to build up before it's trustworthy."""
    stats = _load_backtest_stats()
    entry = stats.get("by_signal", {}).get(f"{signal.kind}_{signal.direction}") if stats else None
    min_n = stats.get("min_sample_for_display", 10) if stats else 10

    tier = conviction_tier(signal.conviction)
    tier_label = _conviction_label(signal.conviction).lower()
    tier_entry = entry.get("tiers", {}).get(tier) if entry else None

    if not tier_entry or tier_entry["decided"] < min_n:
        return "UNDECIDED", (
            f"Not enough backtested history yet for {tier_label}-conviction "
            f"{signal.kind}/{signal.direction} signals to judge this one."
        )

    win_rate = tier_entry["win_rate"]
    win_ok = win_rate >= config.FILTER_MIN_WIN_RATE
    conv_ok = signal.conviction >= config.FILTER_MIN_CONVICTION

    if win_ok and conv_ok:
        return "PASS", (
            f"{win_rate}% backtested win rate for {tier_label}-conviction {signal.kind}/{signal.direction} signals "
            f"clears your {config.FILTER_MIN_WIN_RATE:.0f}% bar, and {signal.conviction}/10 conviction clears "
            f"your {config.FILTER_MIN_CONVICTION}/10 bar."
        )

    misses = []
    if not win_ok:
        misses.append(f"{tier_label}-conviction win rate {win_rate}% is below your {config.FILTER_MIN_WIN_RATE:.0f}% bar")
    if not conv_ok:
        misses.append(f"conviction {signal.conviction}/10 is below your {config.FILTER_MIN_CONVICTION}/10 bar")
    return "FAIL", (" and ".join(misses) + ".").capitalize()


_VERDICT_EMOJI = {"PASS": "✅", "FAIL": "❌", "UNDECIDED": "⚠️"}


def format_embed(signal: Signal, option_note: str) -> dict:
    direction_word = "Bullish" if signal.direction == "bullish" else "Bearish"
    conviction_word = _conviction_label(signal.conviction)
    verdict, verdict_detail = filter_verdict(signal)
    verdict_emoji = _VERDICT_EMOJI.get(verdict, "")
    title = (
        f"{verdict_emoji} {direction_word} {_KIND_LABEL.get(signal.kind, signal.kind)} "
        f"- {config.SYMBOL} ({conviction_word} conviction)"
    )

    # signal.timestamp is the bar's OPEN time (e.g. "11:50" for the
    # 11:50-11:55 bar) -- main.py only ever acts on a bar once it's fully
    # closed (see data.fetch_bars), so displaying the open time made every
    # alert look like it arrived "5 minutes late" even though it fired
    # right on schedule. Show the bar's close time instead -- when this
    # bar's data (and therefore the alert) actually became final.
    bar_close = pd.Timestamp(signal.timestamp) + pd.Timedelta(minutes=interval_minutes(config.INTERVAL))

    fields = [
        {"name": f"Filter: {verdict}", "value": verdict_detail, "inline": False},
        {"name": "Price", "value": f"{signal.price:.2f}", "inline": True},
        {"name": "Time (ET, bar close)", "value": str(bar_close)[:19], "inline": True},
    ]
    if signal.zone is not None:
        fields.append({
            "name": "Zone",
            "value": f"{signal.zone.label()} @ {signal.zone.level:.2f}",
            "inline": True,
        })

    fields.append({"name": "Why it fired", "value": "\n".join(f"- {r}" for r in signal.reasons), "inline": False})
    fields.append({
        "name": f"Conviction: {signal.conviction}/10 ({conviction_word})",
        "value": "\n".join(f"- {r}" for r in signal.conviction_reasons) or "n/a",
        "inline": False,
    })
    fields.append({"name": "Backtested track record", "value": backtest_context_line(signal), "inline": False})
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


def format_result_embed(outcome: dict) -> dict:
    """Follow-up embed for when a tracked position resolves (see
    tracker.py). Distinct from format_embed() -- this reports what
    actually happened, not what the rules predicted."""
    result = outcome["result"]
    direction_word = "Bullish" if outcome["direction"] == "bullish" else "Bearish"
    kind_label = _KIND_LABEL.get(outcome["kind"], outcome["kind"])
    title = f"Result: {result} -- {direction_word} {kind_label} ({config.SYMBOL})"

    color = {"WIN": _COLOR_BULLISH, "LOSS": _COLOR_BEARISH}.get(result, _COLOR_UNDECIDED)

    fields = [
        {"name": "Entry", "value": f"{outcome['entry_price']:.2f} @ {str(outcome['entry_time'])[:19]}", "inline": True},
        {"name": "Exit", "value": f"{outcome['exit_price']:.2f} @ {str(outcome['resolved_at'])[:19]}", "inline": True},
        {"name": "Target / Stop", "value": f"{outcome['target']:.2f} / {outcome['stop']:.2f}", "inline": True},
    ]
    if outcome.get("zone_label"):
        fields.append({"name": "Zone", "value": outcome["zone_label"], "inline": True})
    if outcome.get("filter_verdict"):
        fields.append({"name": "Filter at entry", "value": outcome["filter_verdict"], "inline": True})

    note = {
        "WIN": "Price reached the target distance before the stop.",
        "LOSS": "Price reached the stop distance before the target.",
        "UNDECIDED": "Neither target nor stop was reached within the same trading day -- no clear outcome.",
    }.get(result, "")
    fields.append({"name": "Note", "value": note, "inline": False})

    return {
        "title": title,
        "color": color,
        "fields": fields,
        "footer": {"text": "Live, forward-tracked outcome -- graded in real time, not backtested. Not financial advice."},
    }


def send_result(outcome: dict) -> bool:
    if not config.DISCORD_WEBHOOK_URL:
        print("[alerts] DISCORD_WEBHOOK_URL not set -- skipping result send. Outcome was:", outcome)
        return False

    embed = format_result_embed(outcome)
    resp = requests.post(config.DISCORD_WEBHOOK_URL, json={"embeds": [embed]}, timeout=10)
    if resp.status_code >= 300:
        print(f"[alerts] Discord webhook returned {resp.status_code}: {resp.text[:200]}")
        return False
    return True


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
