"""
Backtest: replay the live signal-detection logic (indicators.py / signals.py,
UNCHANGED -- this imports the exact same functions main.py uses) over
historical bars to see how the current rules would actually have performed,
before trusting them live.

Walk-forward, not a single pass over the whole dataset: at each step,
build_zones()/detect_signals() only ever see bars up to that point -- the
same as what the live bot sees on a real run -- so there's no lookahead
bias in signal *generation*. The same per-zone/direction cooldown used in
main.py is applied here too, so we're not counting alerts that would have
been suppressed in real operation.

Outcome evaluation (this part deliberately DOES use hindsight -- that's the
whole point of grading a past decision): for every signal that fires, look
forward -- capped at the same trading day, since this is aimed at
short-dated 0DTE-style options that don't survive overnight -- for a price
move of >= TARGET_STOP_ATR_MULT * ATR (measured at entry) in the signaled
direction before an equal move against it. Whichever is hit first wins; if
neither is hit within the horizon, the signal is marked UNDECIDED (does not
count as a loss, but doesn't inflate the win rate either).

This measures whether the underlying moved the way the signal predicted --
it does NOT simulate real option P&L (no premium, theta, or IV modeled).
A good win rate here is necessary but not sufficient for a profitable
options trade; entry cost and time decay still have to cooperate.
"""
import argparse
import json
from dataclasses import dataclass
from datetime import datetime, timezone

import pandas as pd

import config
from data import fetch_bars
from indicators import add_core_indicators, build_zones
from signals import detect_signals, Signal, conviction_tier, CONVICTION_TIERS

# Where the compact per-signal-type summary gets written. alerts.py reads
# this (if present) to attach a "backtested track record" line to each
# Discord alert -- see build_stats_summary() below for the shape.
STATS_FILE = "backtest_stats.json"

# Below this many *decided* historical outcomes, alerts.py won't display a
# win rate for that signal type at all -- a win rate computed from a
# handful of trades is more likely to mislead than help.
MIN_SAMPLE_FOR_DISPLAY = 10

# How far price must move (in ATRs measured at entry) to count as a
# "win" or "loss" -- symmetric target/stop, same distance both ways.
# Tighten this for a higher-resolution/higher-nominal-win-rate read on
# small moves; widen it to see whether the signal predicts bigger swings.
TARGET_STOP_ATR_MULT = 1.0

# Cap on how many bars forward to look before giving up and marking a
# signal UNDECIDED (also capped at end-of-day regardless of this value).
MAX_HORIZON_BARS = 48

WARMUP_BARS = max(config.EMA_SLOW, config.RSI_LEN, config.ATR_LEN) + 5


@dataclass
class Outcome:
    signal: Signal
    result: str  # "WIN", "LOSS", "UNDECIDED"
    bars_to_resolve: "int | None"
    mfe_atr: float  # max favorable excursion while open, in ATRs-at-entry
    mae_atr: float  # max adverse excursion while open, in ATRs-at-entry


def evaluate_signal(df: pd.DataFrame, entry_idx: int, signal: Signal, atr_at_entry: float) -> Outcome:
    entry_price = signal.price
    entry_day = df.index[entry_idx].date()
    direction = 1 if signal.direction == "bullish" else -1
    target = entry_price + direction * TARGET_STOP_ATR_MULT * atr_at_entry
    stop = entry_price - direction * TARGET_STOP_ATR_MULT * atr_at_entry

    mfe = 0.0
    mae = 0.0
    end_idx = min(entry_idx + MAX_HORIZON_BARS, len(df) - 1)

    for j in range(entry_idx + 1, end_idx + 1):
        bar = df.iloc[j]
        if bar.name.date() != entry_day:
            break  # don't carry a 0DTE-style setup past the entry day

        if direction == 1:
            favorable = bar["High"] - entry_price
            adverse = entry_price - bar["Low"]
            hit_target = bar["High"] >= target
            hit_stop = bar["Low"] <= stop
        else:
            favorable = entry_price - bar["Low"]
            adverse = bar["High"] - entry_price
            hit_target = bar["Low"] <= target
            hit_stop = bar["High"] >= stop

        mfe = max(mfe, favorable)
        mae = max(mae, adverse)

        if hit_target and hit_stop:
            # Can't tell intrabar order from OHLC alone -- assume the
            # worse outcome rather than flatter the win rate.
            return Outcome(signal, "LOSS", j - entry_idx, mfe / atr_at_entry, mae / atr_at_entry)
        if hit_target:
            return Outcome(signal, "WIN", j - entry_idx, mfe / atr_at_entry, mae / atr_at_entry)
        if hit_stop:
            return Outcome(signal, "LOSS", j - entry_idx, mfe / atr_at_entry, mae / atr_at_entry)

    return Outcome(signal, "UNDECIDED", None, mfe / atr_at_entry, mae / atr_at_entry)


def run_backtest_on_df(df: pd.DataFrame) -> list[Outcome]:
    """Core walk-forward loop. Takes an already-indicator-enriched
    DataFrame (see add_core_indicators) so it can be unit tested without
    a network call -- see test_backtest.py."""
    outcomes: list[Outcome] = []
    last_alert_ts: dict[str, pd.Timestamp] = {}
    cooldown = pd.Timedelta(minutes=config.COOLDOWN_MINUTES)

    for i in range(WARMUP_BARS, len(df)):
        window = df.iloc[: i + 1]
        zones = build_zones(window)
        signals = detect_signals(window, zones)
        if not signals:
            continue

        now = window.index[-1]
        atr_now = window["ATR"].iloc[-1]
        for sig in signals:
            key = sig.dedup_key()
            last_ts = last_alert_ts.get(key)
            if last_ts is not None and (now - last_ts) < cooldown:
                continue
            last_alert_ts[key] = now
            outcomes.append(evaluate_signal(df, i, sig, atr_now))

    return outcomes


def run_backtest(period: str = "60d", interval: str = None) -> list[Outcome]:
    interval = interval or config.INTERVAL
    df = fetch_bars(period=period, interval=interval)
    if df.empty:
        raise SystemExit(
            "No data returned. If this keeps happening, yfinance may be "
            "rate-limiting or the symbol/interval combo has no history "
            "(5m bars are typically only available for the last ~60 days)."
        )
    df = add_core_indicators(df)
    print(f"Loaded {len(df)} bars of {config.SYMBOL} @ {interval}, {df.index[0]} to {df.index[-1]}")
    return run_backtest_on_df(df)


def summarize(outcomes: list[Outcome]) -> pd.DataFrame:
    rows = [{
        "timestamp": o.signal.timestamp,
        "kind": o.signal.kind,
        "direction": o.signal.direction,
        "price": o.signal.price,
        "conviction": o.signal.conviction,
        "conviction_tier": conviction_tier(o.signal.conviction),
        "result": o.result,
        "bars_to_resolve": o.bars_to_resolve,
        "mfe_atr": round(o.mfe_atr, 2),
        "mae_atr": round(o.mae_atr, 2),
    } for o in outcomes]
    return pd.DataFrame(rows)


def print_report(df: pd.DataFrame) -> None:
    if df.empty:
        print("No signals fired during the backtest window.")
        return

    decided = df[df["result"] != "UNDECIDED"]
    print(f"\nTotal signals: {len(df)}")
    print(f"Decided (hit target or stop): {len(decided)}  |  Undecided (timed out / EOD): {len(df) - len(decided)}")

    print("\nBy kind + direction:")
    for (kind, direction), g in df.groupby(["kind", "direction"]):
        decided_g = g[g["result"] != "UNDECIDED"]
        win_rate = (decided_g["result"] == "WIN").mean() * 100 if len(decided_g) else float("nan")
        print(
            f"  {kind:>9s}/{direction:<8s}  n={len(g):3d}  decided={len(decided_g):3d}  "
            f"win_rate={win_rate:5.1f}%  avg_mfe={g['mfe_atr'].mean():.2f} ATR  avg_mae={g['mae_atr'].mean():.2f} ATR"
        )

    # Same breakdown again, but segmented by conviction tier too -- this is
    # the view that matters for judging whether filter_verdict()'s
    # per-tier PASS/FAIL logic (see alerts.py) is working as intended: a
    # kind/direction whose blanket win rate looks mediocre can still have
    # a genuinely strong "high" tier hiding inside it, and vice versa.
    if "conviction_tier" in df.columns:
        print("\nBy kind + direction + conviction tier:")
        for (kind, direction, tier), g in df.groupby(["kind", "direction", "conviction_tier"]):
            decided_g = g[g["result"] != "UNDECIDED"]
            win_rate = (decided_g["result"] == "WIN").mean() * 100 if len(decided_g) else float("nan")
            print(
                f"  {kind:>9s}/{direction:<8s}/{tier:<6s}  n={len(g):3d}  decided={len(decided_g):3d}  "
                f"win_rate={win_rate:5.1f}%  avg_mfe={g['mfe_atr'].mean():.2f} ATR  avg_mae={g['mae_atr'].mean():.2f} ATR"
            )

    overall_decided = df[df["result"] != "UNDECIDED"]
    overall_wr = (overall_decided["result"] == "WIN").mean() * 100 if len(overall_decided) else float("nan")
    print(f"\nOverall win rate (decided only): {overall_wr:.1f}%  (target/stop = {TARGET_STOP_ATR_MULT} ATR each way)")
    print(
        "\nThis measures whether the underlying moved the way the signal predicted,\n"
        "not actual option P&L (no premium/theta/IV modeled). Necessary, not\n"
        "sufficient, for an actually profitable trade."
    )


def _group_stats(g: pd.DataFrame) -> dict:
    """{n, decided, win_rate, avg_mfe_atr, avg_mae_atr} for one slice of
    outcomes -- shared by the blanket per-kind/direction entry and each
    per-tier entry inside it, so both are computed the exact same way."""
    decided_g = g[g["result"] != "UNDECIDED"]
    win_rate = round((decided_g["result"] == "WIN").mean() * 100, 1) if len(decided_g) else None
    return {
        "n": int(len(g)),
        "decided": int(len(decided_g)),
        "win_rate": win_rate,
        "avg_mfe_atr": round(float(g["mfe_atr"].mean()), 2) if len(g) else None,
        "avg_mae_atr": round(float(g["mae_atr"].mean()), 2) if len(g) else None,
    }


def build_stats_summary(df: pd.DataFrame, period: str, interval: str) -> dict:
    """Compact, JSON-able summary of backtest results, keyed by
    "<kind>_<direction>" for an easy lookup from alerts.py. Kept separate
    from the full per-signal CSV (backtest_results.csv) so the file
    committed back to the repo for the live bot to read stays small.

    Each entry carries both a blanket win rate for the whole kind/direction
    (kept for backward compatibility and as a fallback when a tier doesn't
    have enough history yet) AND a "tiers" breakdown segmented by
    conviction band (see signals.conviction_tier). alerts.filter_verdict()
    reads the tier matching each alert's own conviction score, not the
    blanket number -- a blanket win rate mixes barely-qualifying
    low-conviction signals in with clean high-conviction ones, which
    defeats the point of scoring conviction at all. Expect the tiers to
    have noticeably smaller sample sizes than the blanket entry, especially
    early on -- splitting one bucket into three means each needs its own
    history to accumulate before it clears min_sample_for_display."""
    by_signal = {}
    if not df.empty:
        for (kind, direction), g in df.groupby(["kind", "direction"]):
            entry = _group_stats(g)
            tiers = {}
            for tier in CONVICTION_TIERS:
                tier_g = g[g["conviction_tier"] == tier]
                if len(tier_g):
                    tiers[tier] = _group_stats(tier_g)
            entry["tiers"] = tiers
            by_signal[f"{kind}_{direction}"] = entry

    decided_all = df[df["result"] != "UNDECIDED"] if not df.empty else df
    overall_wr = round((decided_all["result"] == "WIN").mean() * 100, 1) if len(decided_all) else None

    return {
        "schema_version": 2,  # v2 adds per-signal "tiers"; v1 readers just won't see it
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "period": period,
        "interval": interval,
        "data_start": str(df["timestamp"].min()) if not df.empty else None,
        "data_end": str(df["timestamp"].max()) if not df.empty else None,
        "target_stop_atr_mult": TARGET_STOP_ATR_MULT,
        "min_sample_for_display": MIN_SAMPLE_FOR_DISPLAY,
        "overall": {"n": int(len(df)), "decided": int(len(decided_all)), "win_rate": overall_wr},
        "by_signal": by_signal,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Backtest the SPY alert bot's signal rules against history.")
    parser.add_argument("--period", default="60d", help="yfinance period string, e.g. 60d, 30d (5m bars cap out around 60d)")
    parser.add_argument("--interval", default=None, help="bar interval, defaults to config.INTERVAL")
    parser.add_argument("--csv", default="backtest_results.csv", help="where to save the per-signal results")
    args = parser.parse_args()

    resolved_interval = args.interval or config.INTERVAL
    outs = run_backtest(period=args.period, interval=args.interval)
    results = summarize(outs)
    if not results.empty:
        results.to_csv(args.csv, index=False)
        print(f"Saved {len(results)} rows to {args.csv}")
    print_report(results)

    stats = build_stats_summary(results, args.period, resolved_interval)
    with open(STATS_FILE, "w") as f:
        json.dump(stats, f, indent=2)
    print(f"Saved summary stats to {STATS_FILE}")
