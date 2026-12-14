"""
Replay benchmark: run each bot version's LIVE code path (what its GitHub Actions
workflow runs) over historical bars on a simulated clock, record the alerts it
would send (fake sender: nothing is ever posted), and score them in options-trader
terms. Compares code versions on the same sessions.

Standard comparison on the Yahoo 5m store (all of it is HOLDOUT, so --holdout):

    .venv\\Scripts\\python.exe replay.py compare --name <run> --holdout

Defaults: baseline_designed = main:persist (old bot, state kept), baseline_asrun =
main:reset (old bot as it really ran on Actions: state lost every run), candidate
= WORKTREE:persist:budget (this branch, budget cron mode). Add
`cand_fast=WORKTREE:persist:fast` for the fast (one long job per day) mode.

Commands:
  replay.py data [--refresh-data]       show / refresh the cached Yahoo 5m bar store
  replay.py compare --name N [options]  replay + score (resumable: rerun the same command)
  replay.py score --name N [--entry-delays auto,0,1,5,10]   re-score a finished run

compare options:
  --configs label=REF:persist|reset[:budget|fast|loop][@KEY=VAL,...] ...   REF = git ref or WORKTREE;
                           @-part = env vars for that bot, e.g. @TIER_C_ENABLED=false
  --bars cache|PATH        5m (or 1m) OHLC(V) source; default the Yahoo 5m store
  --path-bars PATH         1-minute bars to score entries/paths to the minute (e.g. the CFD 1m)
  --spy-daily yf|bars      daily bars for ATR14%: Yahoo SPY daily (default for the store)
                           or rebuilt from --bars (default for other sources, e.g. the CFD)
  --start/--end DATE       replayed sessions (default: all but 4 warm-up sessions)
  --holdout                REQUIRED to replay any session on/after 2025-01-02 (HOLDOUT)
  --restart-gap-sec 0      loop mode: seconds of checks lost each time a ~5h40m run hands over
  --delay-sec 60 --jitter-sec 0 --drop-frac 0 --seed 0   GitHub start delay, random
                           lateness (uniform 0..jitter), share of runs dropped
  --latency-sec 2          simulated seconds per yfinance download
  --entry-delays auto,0,1,5,10   scoring entry delays (minutes after the bar close;
                           auto = the replay's own send time). The first is the headline.
  --restart                start over with new settings (the old run's work dirs are
                           never reused: work dirs are keyed by code + settings)

Periods are pinned by date: DESIGN 2011-2021, VALIDATE 2022-2024, HOLDOUT 2025-01-02 on.
Outputs: .long-horizon/spy-alert-bot-upgrade/runs/<name>/ (report.md, summary.csv,
paired.csv, alerts_<label>.csv, meta.json). Code exports, keyed work dirs and bar
snapshots: .replay_cache/ (gitignored).
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO))

from bench import bars as bars_mod  # noqa: E402
from bench.score import HOLDOUT_START, Path as PricePath, paired, period_of, score_alerts, summarize  # noqa: E402
import market_calendar  # noqa: E402

CACHE = REPO / ".replay_cache"
RUNS = bars_mod.RUN_DIR / "runs"
DEFAULT_CONFIGS = ["baseline_designed=main:persist", "baseline_asrun=main:reset",
                   "candidate=WORKTREE:persist:budget"]
CODE_GLOBS = ["*.py", "*.json", "*.csv", "*.txt", ".github/workflows/*.yml", "archive/workflows/*.yml"]
RUNNER_FILES = ["bench/run_version.py", "bench/sim.py", "bench/bars.py"]


def git_exe() -> str:
    if os.environ.get("GIT"):
        return os.environ["GIT"]
    found = shutil.which("git")
    if found:
        return found
    return r"C:\Users\DownS\AppData\Local\GitHubDesktop\app-3.7.1\resources\app\git\cmd\git.exe"


def export_code(ref: str) -> Path:
    """Directory holding the bot code for `ref` (git ref, or WORKTREE = current files).
    The directory name carries the commit sha / content hash, so it identifies the code."""
    if ref == "WORKTREE":
        files = sorted({p for g in CODE_GLOBS for p in REPO.glob(g) if p.is_file()})
        h = hashlib.sha1()
        for p in files:
            h.update(str(p.relative_to(REPO)).encode())
            h.update(p.read_bytes())
        dest = CACHE / "code" / f"worktree_{h.hexdigest()[:10]}"
        if not dest.exists():
            tmp = dest.with_name(dest.name + ".tmp")
            shutil.rmtree(tmp, ignore_errors=True)
            for p in files:
                q = tmp / p.relative_to(REPO)
                q.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, q)
            tmp.rename(dest)
        return dest
    sha = subprocess.check_output([git_exe(), "rev-parse", ref], cwd=REPO, text=True).strip()
    dest = CACHE / "code" / f"{ref.replace('/', '_')}_{sha[:10]}"
    if not dest.exists():
        data = subprocess.check_output([git_exe(), "archive", "--format=tar", sha], cwd=REPO)
        tmp = dest.with_name(dest.name + ".tmp")
        shutil.rmtree(tmp, ignore_errors=True)
        with tarfile.open(fileobj=io.BytesIO(data)) as tf:
            tf.extractall(tmp, filter="data")
        tmp.rename(dest)
    return dest


def parse_configs(items):
    """label=REF:persist|reset[:budget|fast][@KEY=VAL[,KEY=VAL...]] -> (label, ref, mode, run_mode, env).
    The optional @-part sets environment variables for that bot (e.g. @TIER_C_ENABLED=false)."""
    out = []
    for it in items:
        label, rest = it.split("=", 1)
        env = {}
        if "@" in rest:
            rest, kv = rest.split("@", 1)
            env = dict(x.split("=", 1) for x in kv.split(",") if x)
        parts = rest.split(":")
        run_mode = "budget"
        if parts[-1] in ("budget", "fast", "loop"):
            run_mode = parts.pop()
        mode = parts.pop()
        out.append((label, ":".join(parts), mode, run_mode, env))
    return out


def _hash_df(df: pd.DataFrame) -> str:
    return hashlib.sha1(pd.util.hash_pandas_object(df, index=True).values.tobytes()).hexdigest()[:12]


def _hash_files(paths) -> str:
    h = hashlib.sha1()
    for p in paths:
        h.update(Path(p).read_bytes())
    return h.hexdigest()[:12]


def _snapshot(df: pd.DataFrame, tag: str) -> str:
    p = CACHE / "bars" / f"{tag}_{_hash_df(df)}.csv"
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        df.to_csv(tmp)
        os.replace(tmp, p)
    return str(p)


def build_meta(args) -> dict:
    bars = bars_mod.load_bars(args.bars, refresh=args.refresh_data)
    dates = bars_mod.session_dates(bars)
    start = pd.Timestamp(args.start).date() if args.start else dates[min(4, len(dates) - 1)]
    end = pd.Timestamp(args.end).date() if args.end else dates[-1]
    if pd.Timestamp(end) >= pd.Timestamp(HOLDOUT_START) and not args.holdout:
        raise SystemExit(f"[compare] the range {start}..{end} reaches the HOLDOUT period (from {HOLDOUT_START}). "
                         "Pass --holdout to score it on purpose, or set --end before it.")
    # Keep only what the replay needs: a month of warm-up before `start` (the old bot reads 5 sessions).
    lo = pd.Timestamp(start) - pd.Timedelta(days=45)
    bars = bars[(bars.index.tz_localize(None) >= lo) & (bars.index.date <= end)]
    spy_daily = args.spy_daily or ("yf" if args.bars == "cache" else "bars")
    daily = []
    if spy_daily == "yf":
        daily.append(("SPY", _snapshot(bars_mod.load_daily("SPY"), "daily_SPY")))
    else:
        daily.append(("SPY", "bars"))
    daily.append(("^VIX", _snapshot(bars_mod.load_daily("^VIX"), "daily_VIX")))
    snap = _snapshot(bars, f"bars_{args.name}")
    runner_hash = _hash_files([REPO / f for f in RUNNER_FILES])
    configs = []
    for label, ref, mode, run_mode, env in parse_configs(args.configs):
        code = export_code(ref)
        settings = {"code": code.name, "mode": mode, "run_mode": run_mode, "bars": Path(snap).name,
                    "daily": [(s, Path(p).name) for s, p in daily], "start": str(start), "end": str(end),
                    "delay_sec": args.delay_sec, "jitter_sec": args.jitter_sec, "drop_frac": args.drop_frac,
                    "latency_sec": args.latency_sec, "seed": args.seed, "runner": runner_hash}
        if getattr(args, "restart_gap_sec", 0):
            settings["restart_gap_sec"] = args.restart_gap_sec
        if env:
            settings["env"] = env  # only when set, so runs without env keep their keys
        key = hashlib.sha1(json.dumps(settings, sort_keys=True).encode()).hexdigest()[:10]
        configs.append({"label": label, "ref": ref, "mode": mode, "run_mode": run_mode, "env": env,
                        "code_dir": str(code), "key": key, "settings": settings})
    return {"name": args.name, "bars": snap, "path_bars": args.path_bars, "daily": daily,
            "start": str(start), "end": str(end), "holdout": bool(args.holdout),
            "delay_sec": args.delay_sec, "jitter_sec": args.jitter_sec, "drop_frac": args.drop_frac,
            "latency_sec": args.latency_sec, "seed": args.seed, "entry_delays": args.entry_delays,
            "restart_gap_sec": args.restart_gap_sec,
            "configs": configs}


def workdir(meta, c) -> Path:
    return CACHE / "work" / meta["name"] / f"{c['label']}__{c['key']}"


def cmd_compare(args):
    out_dir = RUNS / args.name
    out_dir.mkdir(parents=True, exist_ok=True)
    meta_path = out_dir / "meta.json"
    meta = build_meta(args)
    if meta_path.exists() and not args.restart:
        old = json.loads(meta_path.read_text())
        same = [(c["label"], c["key"]) for c in old.get("configs", [])] == \
               [(c["label"], c["key"]) for c in meta["configs"]] and old.get("path_bars") == meta["path_bars"]
        if not same:
            raise SystemExit(f"[compare] run '{args.name}' exists with different code or settings. Use a new "
                             "--name, or --restart to replace it (results are never mixed: work dirs are keyed).")
        print(f"[compare] resuming run {args.name} (same code and settings)")
    meta["created"] = time.strftime("%Y-%m-%d %H:%M")
    meta_path.write_text(json.dumps(meta, indent=2))

    procs = []
    for c in meta["configs"]:
        work = workdir(meta, c)
        prog = work / "progress.json"
        if prog.exists() and json.loads(prog.read_text()).get("complete"):
            print(f"[compare] {c['label']}: already complete ({work.name})")
            continue
        work.mkdir(parents=True, exist_ok=True)
        (work / "settings.json").write_text(json.dumps(c["settings"], indent=2))
        cmd = [sys.executable, str(REPO / "bench" / "run_version.py"), "--code-dir", c["code_dir"],
               "--workdir", str(work), "--bars", meta["bars"], "--start", meta["start"], "--end", meta["end"],
               "--mode", c["mode"], "--run-mode", c["run_mode"],
               "--delay-sec", str(meta["delay_sec"]), "--jitter-sec", str(meta["jitter_sec"]),
               "--drop-frac", str(meta["drop_frac"]), "--latency-sec", str(meta["latency_sec"]),
               "--seed", str(meta["seed"]), "--restart-gap-sec", str(meta.get("restart_gap_sec", 0))] + [f"--env={k}={v}" for k, v in c.get("env", {}).items()] \
            + ["--daily"] + [f"{s}={p}" for s, p in meta["daily"]]
        log = open(work / "runner.log", "a", encoding="utf-8")
        print(f"[compare] starting {c['label']} ({c['ref']}:{c['mode']}:{c['run_mode']}) -> {work / 'runner.log'}")
        procs.append((c["label"], subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, cwd=str(work)), log))
    failed = False
    for label, p, log in procs:
        rc = p.wait()
        log.close()
        print(f"[compare] {label} finished rc={rc}")
        failed |= rc != 0
    if failed:
        raise SystemExit("[compare] a replay failed; see runner.log files. Rerun the same command to resume.")
    cmd_score(args, meta)


# ------------------------------------------------------------- report -----
def _p(x, n=1):
    return "-" if x is None or (isinstance(x, float) and not np.isfinite(x)) else f"{100 * x:.{n}f}"


def _f(x, n=3, sign=True):
    if x is None or (isinstance(x, float) and not np.isfinite(x)):
        return "-"
    return f"{x:+.{n}f}" if sign else f"{x:.{n}f}"


def _parse_delays(s):
    out = []
    for x in str(s).split(","):
        x = x.strip()
        out.append(None if x == "auto" else float(x))
    return out


def _dlabel(d):
    return "auto" if d is None else f"{d:g} min"


def cmd_score(args, meta=None):
    out_dir = RUNS / args.name
    meta = meta or json.loads((out_dir / "meta.json").read_text())
    if getattr(args, "entry_delays", None) and args.cmd == "score":
        meta["entry_delays"] = args.entry_delays
    delays = _parse_delays(meta.get("entry_delays", "auto,0,1,5,10"))
    bars = bars_mod.read_any(meta["bars"])
    start, end = pd.Timestamp(meta["start"]).date(), pd.Timestamp(meta["end"]).date()
    sessions = [d for d in bars_mod.session_dates(bars) if start <= d <= end]
    path = None
    if meta.get("path_bars"):
        pb = bars_mod.read_any(meta["path_bars"], base_minutes=1)
        pb = pb[(pb.index.date >= start) & (pb.index.date <= end)]
        path = PricePath(pb)
    else:
        path = PricePath(bars[(bars.index.date >= start) & (bars.index.date <= end)])
    vix = bars_mod.load_daily("^VIX")
    by_period = {}
    for d in sessions:
        by_period.setdefault(period_of(d), []).append(d)

    scored = {}   # (label, delay) -> scored df
    rows = []
    for c in meta["configs"]:
        ap = workdir(meta, c) / "alerts.csv"
        alerts = pd.read_csv(ap) if ap.exists() else pd.DataFrame()
        if len(alerts):
            alerts = alerts[pd.to_datetime(alerts["run_time"], utc=True).dt.tz_convert("America/New_York").dt.date
                            .between(start, end)]
        for dl in delays:
            s = score_alerts(bars, alerts, market_calendar, entry_delay=dl, vix=vix, path=path)
            scored[(c["label"], dl)] = s
            if dl is delays[0] and len(s):
                s.insert(0, "config", c["label"])
                s.to_csv(out_dir / f"alerts_{c['label']}.csv", index=False)
            for pname, ds in by_period.items():
                sub = s[s["date"].isin(ds)] if len(s) else s
                r = {"config": c["label"], "ref": c["ref"], "mode": c["mode"], "run_mode": c["run_mode"],
                     "entry_delay": _dlabel(dl), "period": pname, "from": str(min(ds)), "to": str(max(ds))}
                r.update(summarize(sub, len(ds)))
                rows.append(r)
    summ = pd.DataFrame(rows)
    summ.to_csv(out_dir / "summary.csv", index=False)

    prow = []
    labels = [c["label"] for c in meta["configs"]]
    cands = [c["label"] for c in meta["configs"] if c["ref"] == "WORKTREE"] or labels[-1:]
    bases = [l for l in labels if l not in cands]
    for cand in cands:
        for base in bases + [x for x in cands if x != cand]:
            for pname, ds in by_period.items():
                for r in paired(scored[(cand, delays[0])], scored[(base, delays[0])], ds):
                    prow.append({"candidate": cand, "baseline": base, "period": pname, **r})
    pair = pd.DataFrame(prow)
    pair.to_csv(out_dir / "paired.csv", index=False)
    report = build_report(meta, summ, pair, scored, delays, by_period)
    (out_dir / "report.md").write_text(report, encoding="utf-8")
    print(report)
    print(f"\n[score] wrote {out_dir / 'report.md'}")


def build_report(meta, summ, pair, scored, delays, by_period):
    L = [f"# Replay benchmark: {meta['name']}\n"]
    L.append(f"- Bars: `{Path(meta['bars']).name}`" + (f"; paths scored on 1-minute bars `{Path(meta['path_bars']).name}`"
                                                        if meta.get("path_bars") else "; paths scored on the 5-minute bars")
             + f". Daily: {', '.join(f'{s} from {Path(p).name}' for s, p in meta['daily'])}.")
    L.append(f"- Sessions {meta['start']} to {meta['end']}; periods pinned by date: DESIGN 2011-2021, VALIDATE "
             f"2022-2024, HOLDOUT 2025-01-02 on. Present here: "
             + ", ".join(f"{k} ({len(v)} sessions)" for k, v in by_period.items()) + ".")
    L.append(f"- GitHub scheduling: start {meta['delay_sec']:g}s after each cron fire"
             + (f" + uniform lateness up to {meta['jitter_sec']:g}s" if meta["jitter_sec"] else "")
             + (f", {100 * meta['drop_frac']:.0f}% of runs dropped" if meta["drop_frac"] else "")
             + (f", {meta['restart_gap_sec']:g}s lost at each loop-run restart" if meta.get("restart_gap_sec") else "")
             + f"; {meta['latency_sec']:g}s per yfinance download (seed {meta['seed']}).")
    L.append("- Configs: " + "; ".join(f"`{c['label']}` = {c['ref']} ({c['mode']}, "
                                       f"{c['run_mode'] if c['ref'] == 'WORKTREE' else 'v1 cron'}"
                                       + "".join(f", {k}={v}" for k, v in (c.get("env") or {}).items())
                                       + ", code "
                                       f"`{Path(c['code_dir']).name}`, work `{c['key']}`)" for c in meta["configs"]))
    L.append("- Scoring (bench/score.py): entry = open of the first bar at/after the entry time; headline entry = "
             f"**{_dlabel(delays[0])}**. hit/miss 0.3 = +0.3% / -0.3% touched first by the close; 60m = within 60 "
             "minutes; coin = random direction at the same moment; edge = hit - coin (points, day-clustered SE). "
             "Option = APPROXIMATE 0DTE ATM option (Black-Scholes, IV = prior VIX close, $0.02 round-trip spread), "
             "$ per SPY share (x100 per contract).\n")
    cols = ("| config | alerts/sess | days w/ alert | n scored | hit0.3 / coin | edge0.3 (SE) | 60m hit/miss/coin 0.3 | "
            "edge60 (SE) | hit0.5 / coin | r60 % | rcl % | MFE60/MAE60 % | opt prem $ | opt60 $ (SE) | opt60 win | "
            "opt to close $ | closed / stale / repeat |")
    for pname in by_period:
        L.append(f"## {pname}: headline (entry {_dlabel(delays[0])})\n")
        L.append(cols)
        L.append("|" + "---|" * 17)
        for d in summ[(summ.period == pname) & (summ.entry_delay == _dlabel(delays[0]))].to_dict("records"):
            g = lambda k: d.get(k, np.nan)  # noqa: E731
            L.append(f"| {d['config']} | {g('alerts_per_session'):.2f} | {_p(g('days_with_alert'))}% | {_n(g('scored'))} | "
                     f"{_p(g('hit0.3'))} / {_p(g('coin0.3'))} | {_f(100 * g('edge0.3'), 1)} ({_f(100 * g('edge0.3_se'), 1, False)}) | "
                     f"{_p(g('h60_0.3'))} / {_p(g('m60_0.3'))} / {_p(g('coin60_0.3'))} | "
                     f"{_f(100 * g('edge60_0.3'), 1)} ({_f(100 * g('edge60_0.3_se'), 1, False)}) | "
                     f"{_p(g('hit0.5'))} / {_p(g('coin0.5'))} | {_f(g('r60'))} | {_f(g('rcl'))} | "
                     f"{_f(g('mfe60'), 2, False)} / {_f(g('mae60'), 2, False)} | {_f(g('opt_prem'), 2, False)} | "
                     f"{_f(g('opt60_usd'))} ({_f(g('opt60_usd_se'), 3, False)}) | {_p(g('opt60_win'))}% | "
                     f"{_f(g('optcl_usd'))} | {_n(g('closed_mkt_alerts'))} / {_n(g('stale_alerts'))} / "
                     f"{_n(g('repeat_alerts'))} |")
        L.append("")
        L.append(f"### {pname}: entry-delay sensitivity (edge0.3 pts / edge60 pts / opt60 $)\n")
        L.append("| config | " + " | ".join(_dlabel(x) for x in delays) + " |")
        L.append("|" + "---|" * (len(delays) + 1))
        for c in meta["configs"]:
            cells = []
            for dl in delays:
                r = summ[(summ.period == pname) & (summ.config == c["label"]) & (summ.entry_delay == _dlabel(dl))]
                r = r.iloc[0].to_dict() if len(r) else {}
                cells.append(f"{_f(100 * r.get('edge0.3', np.nan), 1)} / {_f(100 * r.get('edge60_0.3', np.nan), 1)} / "
                             f"{_f(r.get('opt60_usd', np.nan))}")
            L.append(f"| {c['label']} | " + " | ".join(cells) + " |")
        L.append("")
        if len(pair):
            L.append(f"### {pname}: paired, candidate minus baseline on the same sessions (95% CI, session bootstrap)\n")
            L.append("| candidate - baseline | metric | candidate | baseline | diff | 95% CI |")
            L.append("|---|---|---|---|---|---|")
            for d in pair[pair.period == pname].to_dict("records"):
                L.append(f"| {d['candidate']} - {d['baseline']} | {d['metric']} | {_f(d['cand_value'])} | "
                         f"{_f(d['base_value'])} | {_f(d['diff'])} | {_f(d['ci_lo'])} .. {_f(d['ci_hi'])} |")
            L.append("")
    L.append(f"## Breakdown by rule, grade and expected-move tier (entry {_dlabel(delays[0])}, all periods)\n")
    L.append("| config | group | n | hit0.3 / coin | 60m hit/miss 0.3 | r60 % | MFE60/MAE60 % | opt60 $ |")
    L.append("|---|---|---|---|---|---|---|---|")
    n_sess = sum(len(v) for v in by_period.values())
    for c in meta["configs"]:
        s = scored[(c["label"], delays[0])]
        if s.empty or "entry" not in s:
            continue
        s = s[~s["closed"] & s["entry"].notna()]
        groups = [(f"{k}/{d}", g) for (k, d), g in s.groupby(["kind", "direction"])]
        for col in ("grade", "size_tier"):
            if col in s and s[col].astype(str).str.len().gt(0).any():
                groups += [(f"{col}={k}", g) for k, g in s.groupby(s[col].astype(str))]
        for name, g in groups:
            m = summarize(g, n_sess)
            L.append(f"| {c['label']} | {name} | {m['alerts']} | {_p(m.get('hit0.3'))} / {_p(m.get('coin0.3'))} | "
                     f"{_p(m.get('h60_0.3'))} / {_p(m.get('m60_0.3'))} | {_f(m.get('r60'))} | "
                     f"{_f(m.get('mfe60'), 2, False)} / {_f(m.get('mae60'), 2, False)} | {_f(m.get('opt60_usd'))} |")
    L.append("")
    return "\n".join(L)


def _n(x):
    return "-" if x is None or (isinstance(x, float) and not np.isfinite(x)) else str(int(x))


def cmd_data(args):
    b = bars_mod.load_bars(args.bars, refresh=args.refresh_data)
    d = bars_mod.session_dates(b)
    print(f"{len(b)} bars, {len(d)} sessions, {d[0]} -> {d[-1]}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("compare", "score", "data"):
        p = sub.add_parser(name)
        p.add_argument("--bars", default="cache")
        p.add_argument("--refresh-data", action="store_true")
        if name in ("compare", "score"):
            p.add_argument("--name", required=True)
            p.add_argument("--entry-delays", default="auto,0,1,5,10")
        if name == "compare":
            p.add_argument("--configs", nargs="+", default=DEFAULT_CONFIGS)
            p.add_argument("--path-bars")
            p.add_argument("--spy-daily", choices=["yf", "bars"])
            p.add_argument("--start")
            p.add_argument("--end")
            p.add_argument("--holdout", action="store_true")
            p.add_argument("--delay-sec", type=float, default=60)
            p.add_argument("--jitter-sec", type=float, default=0)
            p.add_argument("--drop-frac", type=float, default=0)
            p.add_argument("--latency-sec", type=float, default=2)
            p.add_argument("--seed", type=int, default=0)
            p.add_argument("--restart-gap-sec", type=float, default=0)
            p.add_argument("--restart", action="store_true")
    args = ap.parse_args(argv)
    {"compare": cmd_compare, "score": cmd_score, "data": cmd_data}[args.cmd](args)


if __name__ == "__main__":
    main()
