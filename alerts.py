"""
Discord delivery via a plain webhook (DISCORD_WEBHOOK_URL). With no webhook
set, the message is printed instead of sent (dry runs, tests, the replay).

What an alert is: a "SPY is moving" note, NOT a trade signal.
The one-shot out-of-sample test (2025-01 to 2026-11, real SPY, 479 sessions,
.long-horizon/spy-alert-bot-upgrade/HOLDOUT_RESULT.md) found no direction edge
for any rule family: every one was at or below a coin flip at the same minute
(A -2.4, B -4.8, C -2.3 points; all -2.9). So the alert says:
  - which way SPY is moving and how far it is from today's open (% and ATR units);
  - the MOVE SIZE tier from ATR14% (the only label that ordered anything out of
    sample) and what that tier has meant: the typical high-low range over the
    next 60 minutes, per tier, before 2025 and in 2025-26;
  - the rule that fired (the internal A/B/C family is not shown as strength);
  - one line that it has no direction edge, and the 0DTE reality check.
No direction confidence, no calls/puts bias, no target/stop, no per-rule record.
"""
from __future__ import annotations

import requests

import config

# Typical range over the 60 minutes after the alert (60-min high minus 60-min low,
# as % of the alert price; mean over alerts), by move-size tier. The tier cuts are the
# pre-registered ATR_TIER_CUTS (1.1% / 1.5% ATR14 a day); these numbers only describe them.
#   pre-2025: replay of this bot on SPX CFD 1-minute data, 2022-2024
#             (runs/w3_cfd_validate_loop, n = 500 / 264 / 423);
#   2025-26:  the one-shot holdout on real SPY (runs/final_holdout_fix, n = 497 / 270 / 177).
RANGE_60 = {"LOW": (0.34, 0.33), "MEDIUM": (0.45, 0.49), "HIGH": (0.68, 0.78)}

TIER_RULE = {
    "LOW": "ATR14 under {lo:g}%/day",
    "MEDIUM": "ATR14 {lo:g}-{hi:g}%/day",
    "HIGH": "ATR14 over {hi:g}%/day",
}

NO_EDGE = ("No direction edge out of sample (2025-26): this describes the move, it does not predict it. "
           "These alerts did no better than a coin flip at the same minute.")

OPTION_NOTE = ("0DTE reality check: a rough at-the-money 0DTE option estimate (Black-Scholes, IV = VIX) lost money "
               "on average for every rule family; premium decay and the spread ate it.")

NAME = {
    "opening_drive": "Opening drive",
    "od_failure": "Opening-drive FAILURE (reversal)",
    "trend_continuation": "Trend-day continuation",
    "trend_cont_lowvix": "Trend continuation (low VIX)",
    "od_lowvix": "Opening drive (low VIX)",
    "pullback": "Trend pullback resuming",
    "pm_break": "Afternoon range break",
    "pdhl_reclaim": "Prior-day high/low cross against the day's move",
    "round_level": "Round-number level cross",
    "ib_fade": "First-hour range fade",
}

# What happened (description only; no record, no advice).
WHAT = {
    "opening_drive": "SPY moved {way} from the open into {t} by at least {od_k:g} x ATR14.",
    "od_failure": "This morning's opening drive failed: price is back through the open.",
    "trend_continuation": "Trend day: SPY is at least {f2_k:g} x ATR14 from the open and near the {ext} of its range.",
}


def _way(a) -> str:
    return "UP" if a.sign > 0 else "DOWN"


def _title(a) -> str:
    return (f"SPY moving {_way(a)} | {a.move_pct:+.2f}% from open | move size {a.size_tier} | "
            f"{NAME.get(a.kind, a.kind)} | {a.bar_close.strftime('%H:%M')} ET")


def size_lines(a) -> list[str]:
    lo, hi = config.ATR_TIER_CUTS
    pre, hold = ("/".join(f"{RANGE_60[k][i]:.2f}" for k in RANGE_60) for i in (0, 1))
    return [
        f"Move size: {a.size_tier} = {TIER_RULE[a.size_tier].format(lo=lo, hi=hi)} (today {a.atr_pct:.2f}%). "
        f"Prior VIX close {a.vix_prev:.1f}.",
        f"Typical next-60-min range (high minus low), LOW/MEDIUM/HIGH: {pre}% before 2025 (2022-24 replay, "
        f"SPX CFD); {hold}% in 2025-26 (real SPY). Both ways; not a direction call.",
    ]


def format_lines(a) -> list[str]:
    k = (a.move_pct / 100) / (a.atr_pct / 100)
    lines = [
        f"Move: {a.price:.2f} at the {a.bar_close.strftime('%H:%M')} bar close, {a.move_pct:+.2f}% from today's "
        f"open {a.open_price:.2f} ({k:+.2f} x ATR14)",
    ]
    lines += size_lines(a)
    what = WHAT.get(a.kind)
    rule = f"Rule: {NAME.get(a.kind, a.kind)} (family {a.grade})"
    if what:
        rule += ". " + what.format(way=_way(a).lower(), t=a.bar_close.strftime("%H:%M"),
                                   ext="high" if a.sign > 0 else "low", od_k=config.OD_K, f2_k=config.F2_K)
    lines.append(rule)
    if a.kind == "opening_drive":
        lines.append(f"Watch: a close back through today's open by {config.ODF_MARGIN:g} ATR before "
                     f"{config.ODF_DEADLINE} sends a reversal alert.")
    lines.append(NO_EDGE)
    lines.append(OPTION_NOTE)
    return lines


def format_message(a) -> str:
    """The exact text that goes to Discord (title + body)."""
    return "\n".join([f"**{_title(a)}**"] + format_lines(a))


def format_embed(a) -> dict:
    return {"title": _title(a), "description": "\n".join(format_lines(a)),
            "color": (0x2ECC71 if a.sign > 0 else 0xE74C3C),
            "footer": {"text": "Not financial advice. Rule: " + "; ".join(a.reasons)}}


def send_alert(a) -> bool:
    if not config.DISCORD_WEBHOOK_URL:
        print("[alerts] DISCORD_WEBHOOK_URL not set -- not sending. The message would be:\n"
              + format_message(a) + "\n[footer] Not financial advice. Rule: " + "; ".join(a.reasons))
        return False
    try:
        resp = requests.post(config.DISCORD_WEBHOOK_URL, json={"embeds": [format_embed(a)]}, timeout=10)
    except Exception as exc:
        print(f"[alerts] Discord post failed: {type(exc).__name__}: {exc}")
        return False
    if resp.status_code >= 300:
        print(f"[alerts] Discord webhook returned {resp.status_code}: {resp.text[:200]}")
        return False
    return True
