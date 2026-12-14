"""
Subprocess entry point: replay ONE code version's live path over a schedule and
write the alerts it would have sent (fake sender: nothing is ever posted).

    python bench/run_version.py --code-dir DIR --workdir DIR --bars CSV
        --start YYYY-MM-DD --end YYYY-MM-DD [--mode persist|reset] [--run-mode budget|fast]
        [--daily SYMBOL=CSV ...] [--delay-sec 60] [--jitter-sec 0] [--drop-frac 0]
        [--latency-sec 2] [--seed 0]

--code-dir  the bot's modules (a `git archive` export of a ref, or a snapshot of
            the working tree). Its own workflow file supplies the cron schedule:
              old bot (no main.run_day):  spy_bot.yml, main.run_once() per cron fire
              --run-mode budget:          spy_bot.yml, main.run_once() per cron fire
              --run-mode fast:            spy_bot_fast.yml, main.run_day() per cron fire
              --run-mode loop:            the self-restarting loop (spy_bot.yml, the default since
                                          W3): main.run_once() at each check time (new bot:
                                          gate.check_times; old bot: every 5 min + 10 s), with the
                                          chain model of bench.sim.loop_schedule; --restart-gap-sec
                                          = checks lost between chained runs
              (budget mode of the new bot reads archive/workflows/spy_bot_budget_cron.yml)
--workdir   cwd for the bot: state.json, alerts_log.csv etc. live here, seeded
            from the code dir's committed copies (a fresh Actions checkout).
--mode      persist = state carries over between runs (as designed: Actions cache
            or committed state). reset = every run starts from the committed
            files (state lost; what the audit found the old bot did on Actions).
--daily     daily bars the feed serves for interval=1d, e.g. ^VIX=path.csv
            SPY=path.csv; SPY=bars means "rebuilt from --bars".
--delay-sec / --jitter-sec / --drop-frac   GitHub scheduling: fixed start delay,
            plus uniform random lateness up to jitter, and the share of runs
            GitHub silently drops (seeded).
--latency-sec  simulated seconds each yfinance download takes.
--env KEY=VAL  environment for the bot (repeatable), e.g. TIER_C_ENABLED=false.

Resumable: progress.json lists finished days; the state files are snapshotted
after each finished day and restored on restart; outputs are trimmed to
finished days.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

STATE_FILES = ["state.json", "alerts_log.csv", "backtest_stats.json", "open_positions.json", "live_results_log.csv"]


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--code-dir", required=True)
    ap.add_argument("--workdir", required=True)
    ap.add_argument("--bars", required=True)
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    ap.add_argument("--mode", choices=["persist", "reset"], default="persist")
    ap.add_argument("--run-mode", choices=["budget", "fast", "loop"], default="budget")
    ap.add_argument("--restart-gap-sec", type=float, default=0)
    ap.add_argument("--daily", nargs="*", default=[])
    ap.add_argument("--delay-sec", type=float, default=60)
    ap.add_argument("--jitter-sec", type=float, default=0)
    ap.add_argument("--drop-frac", type=float, default=0)
    ap.add_argument("--latency-sec", type=float, default=0)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--env", action="append", default=[], help="KEY=VAL for the bot (e.g. TIER_C_ENABLED=false)")
    args = ap.parse_args(argv)

    code_dir = Path(args.code_dir).resolve()
    workdir = Path(args.workdir).resolve()
    repo = Path(__file__).resolve().parents[1]
    # Bot modules must come from code_dir; bench helpers from the repo (last).
    sys.path[:] = [str(code_dir)] + [p for p in sys.path[1:] if Path(p or ".").resolve() != repo] + [str(repo)]
    os.environ["DISCORD_WEBHOOK_URL"] = ""
    for k in list(os.environ):
        if k in ("LOOKBACK_PERIOD", "INTERVAL", "SYMBOL", "STATE_FILE", "LOG_FILE", "HTF_FILTER_ENABLED",
                 "SIGNALS", "SCHEDULE_CRON", "MAX_ALERT_DELAY_MINUTES") or k.startswith(("OD_", "ODF_")):
            os.environ.pop(k, None)
    for kv in args.env:
        k, v = kv.split("=", 1)
        os.environ[k] = v

    import pandas as pd
    from bench.sim import Feed, Simulator, loop_schedule, schedule_pairs, workflow_crons
    from bench.bars import daily_from_bars, read_any

    workdir.mkdir(parents=True, exist_ok=True)
    pristine = workdir / ".pristine"
    snap = workdir / ".snapshot"
    progress_path = workdir / "progress.json"
    alerts_path = workdir / "alerts.csv"
    results_path = workdir / "results.csv"

    if not pristine.exists():
        pristine.mkdir()
        for f in STATE_FILES:
            if (code_dir / f).exists():
                shutil.copy2(code_dir / f, pristine / f)

    def restore(src: Path):
        for f in STATE_FILES:
            if (workdir / f).exists():
                (workdir / f).unlink()
            if (src / f).exists():
                shutil.copy2(src / f, workdir / f)

    progress = json.loads(progress_path.read_text()) if progress_path.exists() else {"done": []}
    done = set(progress["done"])
    restore(snap if (done and snap.exists()) else pristine)
    for p in (alerts_path, results_path):
        if p.exists():
            df = pd.read_csv(p)
            if len(df):
                keep = df["run_time"].str[:10].isin(done)
                df[keep].to_csv(p, index=False)

    os.chdir(workdir)
    import main as bot_main  # noqa: E402  (from code_dir)

    bars = read_any(args.bars)
    daily = {}
    for item in args.daily:
        sym, path = item.split("=", 1)
        if path == "bars":
            daily[sym] = daily_from_bars(bars)
        else:
            d = pd.read_csv(path, index_col=0, parse_dates=True)
            d.columns = [c.title() for c in d.columns]
            daily[sym] = d
    feed = Feed(bars, daily=daily)
    new_bot = hasattr(bot_main, "run_day")
    fast = new_bot and args.run_mode == "fast"
    if args.run_mode == "loop":
        if (code_dir / "gate.py").exists() and new_bot:
            import gate as bot_gate  # noqa: E402  (from code_dir: the bot's own check schedule)
            times_fn = bot_gate.check_times
        else:
            from bench.sim import old_loop_check_times as times_fn
        crons = ["loop"]
        pairs = loop_schedule(times_fn, args.start, args.end, args.delay_sec, args.jitter_sec, args.drop_frac,
                              args.restart_gap_sec, args.seed)
    else:
        wf = code_dir / ".github" / "workflows" / ("spy_bot_fast.yml" if fast else "spy_bot.yml")
        arch = code_dir / "archive" / "workflows" / "spy_bot_budget_cron.yml"
        if new_bot and not fast and arch.exists():
            wf = arch  # the budget cron mode lives in archive/ since the loop became the default
        crons = workflow_crons(wf)
        pairs = schedule_pairs(crons, args.start, args.end, args.delay_sec, args.jitter_sec, args.drop_frac,
                               args.seed)
    by_day: dict[str, list] = {}
    for t, c in pairs:
        by_day.setdefault(str(t.date()), []).append((t, c))

    log = open(workdir / "run_log.txt", "a", encoding="utf-8")
    t0 = time.time()
    print(f"[runner] {code_dir.name} mode={args.mode} run_mode={'fast' if fast else ('budget' if new_bot else 'v1')} "
          f"crons={crons} days={len(by_day)} runs={len(pairs)} resuming_after={len(done)} days", flush=True)
    with Simulator(bot_main, feed, log_stream=log) as sim:
        for day, day_runs in by_day.items():
            if day in done:
                continue
            n_alerts0, n_res0 = len(sim.rec.alerts), len(sim.rec.results)
            for t, c in day_runs:
                if args.mode == "reset":
                    restore(pristine)
                if fast:
                    sim.run_day(t, schedule=c, latency_sec=args.latency_sec)
                else:
                    sim.run(t, latency_sec=args.latency_sec)
            new_alerts = sim.rec.alerts[n_alerts0:]
            new_res = sim.rec.results[n_res0:]
            if snap.exists():
                shutil.rmtree(snap)
            snap.mkdir()
            for f in STATE_FILES:
                if (workdir / f).exists():
                    shutil.copy2(workdir / f, snap / f)
            for rows, path in ((new_alerts, alerts_path), (new_res, results_path)):
                if rows:
                    pd.DataFrame(rows).to_csv(path, mode="a", header=not path.exists(), index=False)
            done.add(day)
            progress_path.write_text(json.dumps({"done": sorted(done)}))
            print(f"[runner] {day}: runs={len(day_runs)} alerts={len(new_alerts)} results={len(new_res)} "
                  f"elapsed={time.time() - t0:.0f}s", flush=True)
    log.close()
    progress["complete"] = True
    progress["done"] = sorted(done)
    progress_path.write_text(json.dumps(progress))
    print("[runner] complete", flush=True)


if __name__ == "__main__":
    main()
