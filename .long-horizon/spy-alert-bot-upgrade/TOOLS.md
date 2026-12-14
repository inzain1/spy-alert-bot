# TOOLS — spy-alert-bot-upgrade

- **git**: `C:\Users\DownS\AppData\Local\GitHubDesktop\app-3.7.1\resources\app\git\cmd\git.exe` (not on PATH). Local commits only, never push.
- **python**: Python 3.12 installed user-scope via winget (path recorded once verified).

## Replay benchmark (W1): the bot's live path replayed over history

`replay.py` + `bench/` run `main.run_once()`, exactly what `spy_bot.yml` runs. Each run happens at every cron time of that code version's own workflow, plus a 60 s start delay, with:
- a simulated clock (time-machine);
- simulated yfinance: only bars started by "now", the forming bar reduced to its open, and the last 5 sessions;
- a fake Discord sender (`requests.post` is blocked).

Dev dependencies: `.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt` (pytest, time-machine).

Standard comparison, one command (about 2-3 min for 60 days; resumable, so rerun the same command after an interruption):

    .\.venv\Scripts\python.exe replay.py compare --name <run-name>

- Default configs:
  - `baseline_designed` = git ref `main`, state persists (the bot as designed).
  - `baseline_asrun` = `main`, state reset every run (what Actions really did; audit T1).
  - `candidate` = the working tree, state persists.
- Other configs: `--configs label=REF:persist|reset ...`, where REF is any git ref or `WORKTREE`.
- Split: the last 33% of sessions are held out (`--test-frac`, or `--split-date YYYY-MM-DD`). The report labels train vs test. Tune on train only.
- Data:
  - Default `--bars cache` is the accumulating Yahoo SPY 5m store at `.long-horizon/spy-alert-bot-upgrade/cache/SPY_5m.csv`. `--refresh-data` merges in Yahoo's latest 60 days, so the store grows every time it is refreshed.
  - `--bars <csv|csv.gz|parquet>` takes any OHLCV file. 1m data is resampled to 5m, naive times are read as New York time, and non-NYSE days are dropped. With no Volume column it uses a constant, so volume-gated rules never fire. Example: `--bars .long-horizon\spy-alert-bot-upgrade\data\histdata\spx_cfd_5m_rth_ET.csv.gz --start 2025-01-02` (about 1 s per session per config).
- Scheduler realism: `--delay-sec 60 --jitter-sec 0 --drop-frac 0` (random GitHub lateness and dropped runs, seeded).
- Outputs:
  - `.long-horizon/spy-alert-bot-upgrade/runs/<name>/`: `report.md`, `summary.csv`, `alerts_<label>.csv` (every alert with its scores), `meta.json`.
  - Code exports, bot work dirs (`state.json` etc.), runner logs and frozen bar snapshots go to `.replay_cache/` (gitignored).
  - `replay.py score --name <name>` re-scores finished runs.
- Metrics:
  - Entry is the alert bar's close.
  - Moves are in the alert's direction at 15, 30 and 60 min and to the close, in % and $, plus MFE and MAE over 60 min.
  - hit@0.15/0.25/0.40% = +X% is reached before -X% by the close. "false" = -0.25% first.
  - Drift baselines at the same moments: always-long, always-short, random direction (the average of the two).
  - Also reported: closed-market, stale, repeat and opposite-direction alerts, cooldown violations, and a session-bootstrap 95% CI.

Tests: `.\.venv\Scripts\python.exe -m pytest -q`.
- Every test runs in a temp cwd, so tests never touch repo files.
- `test_must_fail.py` holds PLAN section 5 (a)-(d). `test_workflow.py` runs the workflow's save-state step with sh + git.
- Show the must-fail cases failing on the old code:

      .\.venv\Scripts\python.exe -m pytest -q test_must_fail.py test_workflow.py --code-dir .replay_cache\code\main_<sha10>

  The export dir is created by `replay.py compare`.

## W2: bot v2 (tiered R3 rules) + replay benchmark v2 (2026-12-10)
This section supersedes the replay notes above where they differ. The split is now pinned by date, the metrics are
the 0.3% bracket, 60-min and option proxy, and work dirs are keyed by code and settings.
- Tests: `.\.venv\Scripts\python.exe -m pytest -q` (about 2.5 min). Must-fail: `test_must_fail.py` (both run modes).
- Mutation check of the must-fail tests: `.\.venv\Scripts\python.exe .long-horizon\spy-alert-bot-upgrade\w2\mutate.py [names]`
  -> `w2\mutate_out.txt`.
- Dry run, never posts: `.\.venv\Scripts\python.exe main.py --dry-run-at "2026-11-02 09:31" --offline [--fast]`.
  Example output: `w2\dryrun_2026-11-02_budget.txt`.
- Replay, run in the background. Each run writes `runs/<name>/report.md`, `summary.csv` and `alerts_<label>.csv`:
  - Configs: `label=REF:persist|reset[:budget|fast]`. Periods: DESIGN 2011-21, VALIDATE 2022-24,
    HOLDOUT 2025-01-02 on. Holdout dates need `--holdout`.
  - Lateness: `--delay-sec 60 --jitter-sec 0 --drop-frac 0 --latency-sec 2`. Entry delays scored: auto, 0, 1, 5, 10.
  - CFD validate (about 2 h per config):
    `replay.py compare --name w2r3_cfd_validate --bars .long-horizon\spy-alert-bot-upgrade\data\histdata\spx_cfd_5m_rth_ET.csv.gz --path-bars .long-horizon\spy-alert-bot-upgrade\data\histdata\spx_cfd_1m_rth_ET.csv.gz --start 2022-01-03 --end 2024-12-31 --configs tiered_budget=WORKTREE:persist:budget tiered_fast=WORKTREE:persist:fast`
  - Yahoo store, old vs new (about 15 min):
    `replay.py compare --name w2r3_yf_holdout --holdout --configs baseline_designed=main:persist baseline_asrun=main:reset tiered_budget=WORKTREE:persist:budget tiered_fast=WORKTREE:persist:fast`
- Research reproduction (event by event, with the research scorer):
  - `w2\compare_r3.py w2r3_cfd_validate tiered_fast` -> `w2\compare_r3_*.txt`
  - R1/R2 two-rule version: `w2\compare_r1.py w2_cfd_validate cand_fast`

## W3: loop run model + the final holdout (2026-12-11)
Supersedes the budget-mode notes above for the default bot.
- Default workflow = self-restarting loop (`.github/workflows/spy_bot.yml`); check schedule in `gate.py`
  (`python gate.py --next-check`). Budget cron archived: `archive/workflows/spy_bot_budget_cron.yml`.
- Replay run models: `label=REF:persist|reset:loop|budget|fast[@KEY=VAL,...]`. Loop realism:
  `--delay-sec 0 --jitter-sec 10` (checks 20-30 s after each close), `--restart-gap-sec 300 --drop-frac 0.05`.
- Mutation check (C2 + loop mutants): `.\.venv\Scripts\python.exe .long-horizon\spy-alert-bot-upgrade\w3\mutate.py`
  -> `w3\mutate_out.txt`.
- Holdout input (conversion only): `.\.venv\Scripts\python.exe .long-horizon\spy-alert-bot-upgrade\w3\prep_holdout.py`
  -> `w3\data\spy_alpaca_1m_ET_2024-11_2026-11.csv.gz`.
- FINAL HOLDOUT (run once; background; resumable by rerunning the same command):

      $D=".long-horizon\spy-alert-bot-upgrade\w3\data\spy_alpaca_1m_ET_2024-11_2026-11.csv.gz"
      .\.venv\Scripts\python.exe replay.py compare --name final_holdout --holdout --bars $D --path-bars $D --start 2025-01-02 --end 2026-11-30 --delay-sec 0 --jitter-sec 10 --configs old_designed=main:persist:loop old_asrun=main:reset:loop new=WORKTREE:persist:loop new_AB=WORKTREE:persist:loop@TIER_C_ENABLED=false
      .\.venv\Scripts\python.exe replay.py compare --name final_holdout_gaps --holdout --bars $D --path-bars $D --start 2025-01-02 --end 2026-11-30 --delay-sec 0 --jitter-sec 10 --restart-gap-sec 300 --drop-frac 0.05 --configs old_designed=main:persist:loop new=WORKTREE:persist:loop new_AB=WORKTREE:persist:loop@TIER_C_ENABLED=false
      $H=".long-horizon\spy-alert-bot-upgrade\data\histdata"
      .\.venv\Scripts\python.exe replay.py compare --name final_holdout_cfd --holdout --bars $H\spx_cfd_5m_rth_ET.csv.gz --path-bars $H\spx_cfd_1m_rth_ET.csv.gz --start 2025-01-02 --end 2026-11-30 --delay-sec 0 --jitter-sec 10 --configs old_designed=main:persist:loop new=WORKTREE:persist:loop new_AB=WORKTREE:persist:loop@TIER_C_ENABLED=false

  Then per tier / per year / paired CIs: `w3\final_report.py --name final_holdout` (same for _gaps, _cfd)
  -> `runs\<name>\tiers.md`. Plain-language result: `HOLDOUT_RESULT.md`.

### W3 holdout after the VIX holiday-row fix (b66ca92)
The holdout was rerun once under new names (the commands above with `--name final_holdout_fix`,
`final_holdout_fix_gaps` (`--restart-gap-sec 300 --drop-frac 0.05`) and `final_holdout_fix_cfd`), configs
`old_designed=main:persist:loop new=WORKTREE:persist:loop new_AB=WORKTREE:persist:loop@TIER_C_ENABLED=false`.
Tables: `.venv\Scripts\python.exe .long-horizon\spy-alert-bot-upgrade\w3\final_report.py --name <run>` -> runs/<run>/tiers.md.
Start parallel compares a few seconds apart (they can race exporting the same WORKTREE code dir).
