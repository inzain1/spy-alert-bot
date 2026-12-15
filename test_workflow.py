"""
Workflow checks for the v2 bot (reads the workflows of the code version under
test, so `--code-dir` aware):

  - the loop workflow (default): real YAML triggers, one-checker guard, the gate
    before any install, state restored/saved around the loop and saved BEFORE the
    next run is started (always: the chain runs around the clock); the check
    schedule (gate.py) hits every decision bar twice within a minute;
  - the fast workflow's two DST twin lines: exactly one of them starts the job
    in the 09:xx ET hour on any date (the other exits at once);
  - the "commit the alert log" step (once per run) really commits and pushes the
    cached log (sh + git, temp repo with a bare origin), adds each alert once,
    and makes no commit when there is nothing new.
"""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pandas as pd
import pytest

import main
from bench.sim import cron_times, workflow_crons

GIT_DESKTOP = Path(r"C:\Users\DownS\AppData\Local\GitHubDesktop\app-3.7.1\resources\app\git")
WF = Path(main.__file__).resolve().parent / ".github" / "workflows"
ET = "America/New_York"


def _tool(name):
    found = shutil.which(name)
    if found:
        return found
    for sub in ("cmd", "usr/bin", "bin"):
        p = GIT_DESKTOP / sub / f"{name}.exe"
        if p.exists():
            return str(p)
    return None


def _step_script(workflow: Path, needle: str) -> str:
    """The `run: |` block of the step containing `needle`."""
    lines = workflow.read_text(encoding="utf-8").splitlines()
    blocks, cur, indent = [], None, None
    for line in lines:
        if cur is not None:
            if line.strip() == "" or len(line) - len(line.lstrip()) > indent:
                cur.append(line)
                continue
            blocks.append(cur)
            cur = None
        m = re.match(r"^(\s*)run:\s*\|\s*$", line)
        if m:
            cur, indent = [], len(m.group(1))
    if cur is not None:
        blocks.append(cur)
    scripts = ["\n".join(b) for b in blocks if needle in "\n".join(b)]
    assert scripts, f"no step with {needle!r} in {workflow}"
    body = scripts[-1]
    pad = min(len(x) - len(x.lstrip()) for x in body.splitlines() if x.strip())
    return "\n".join(x[pad:] for x in body.splitlines()) + "\n"


def _yaml(name):
    yaml = pytest.importorskip("yaml")
    d = yaml.safe_load((WF / name).read_text(encoding="utf-8"))
    return d, d.get("on", d.get(True))   # PyYAML (YAML 1.1) reads the key `on` as True


@pytest.mark.parametrize("name", ["spy_bot.yml", "spy_bot_fast.yml", "backtest.yml"])
def test_workflow_yaml_triggers(name):
    """C2: a comment swallowed `workflow_dispatch:` once. Parse the real YAML."""
    d, on = _yaml(name)
    assert isinstance(on, dict), on
    assert "workflow_dispatch" in on, on
    if name == "spy_bot.yml":
        sched = on.get("schedule")
        assert sched and all(isinstance(x, dict) and set(x) == {"cron"} for x in sched), sched
        assert [x["cron"] for x in sched] == workflow_crons(WF / name)


@pytest.mark.parametrize("week", [("2026-07-06", "2026-07-10"), ("2026-12-07", "2026-12-11"),
                                  ("2026-03-09", "2026-03-13"), ("2026-11-02", "2026-11-06")])
def test_loop_backup_kicks_cover_the_morning_in_both_dst_offsets(week):
    """The backup schedule kicks the chain before the first check every weekday, summer and winter,
    and again during the session (GitHub's schedule is unreliable)."""
    t = [x.tz_convert(ET) for x in cron_times(workflow_crons(WF / "spy_bot.yml"), *week)]
    for d in sorted({x.date() for x in t}):
        hm = [x.strftime("%H:%M") for x in t if x.date() == d]
        assert any(h < "10:00" for h in hm), hm
        assert sum("10:00" <= h <= "15:30" for h in hm) >= 5, hm


def _steps():
    d, _ = _yaml("spy_bot.yml")
    return d, d["jobs"]["check"]["steps"]


def test_loop_workflow_structure():
    d, steps = _steps()
    assert d["permissions"] == {"contents": "write", "actions": "write"}
    ids = [s.get("id") for s in steps]
    names = [s.get("name") or s.get("uses") for s in steps]
    g = ids.index("guard")
    assert g == 0 and "status=in_progress" in steps[g]["run"] and "status=queued" in steps[g]["run"]  # one checker
    assert 'if [ "$older" = "0" ] && [ "$queued" = "0" ]; then' in steps[g]["run"]
    gate = ids.index("gate")
    assert "gate.py --next-check" in steps[gate]["run"] and "steps.guard.outputs.run == 'true'" in steps[gate]["if"]
    for i, s in enumerate(steps):   # nothing restored / installed / run before the guard and the gate
        if i > gate and s.get("name") not in ("Start the next run",):
            assert "steps.gate.outputs.run == 'true'" in s.get("if", ""), names[i]
    loop = steps[ids.index("loop")]["run"]
    assert "python realtime.py" in loop and "realtime.py --next-check" in loop and "chain=true" in loop
    assert "secrets.APCA_API_KEY_ID" in str(steps[ids.index("loop")].get("env"))
    assert '"none"' in loop and "error" in loop          # idles when nothing is left; fails open on gate errors
    restore = names.index("Restore bot state")
    save = names.index("Save bot state")
    commit = names.index("Commit the alert log")
    chain = names.index("Start the next run")
    assert restore < ids.index("loop") < save < chain and commit < chain   # state saved BEFORE the next run starts
    assert "always()" in steps[save]["if"] and "always()" in steps[commit]["if"]
    assert steps[chain]["if"] == "always() && steps.loop.outputs.chain == 'true'"
    assert "gh workflow run spy_bot.yml" in steps[chain]["run"]
    # the loop publishes each new alert at once (for the dashboard); the end-of-run step catches the rest
    assert sum("git commit" in (s.get("run") or "") for s in steps) == 2
    assert "publish" in loop and "docs/alerts_log.csv" in loop and "[skip ci]" not in loop   # Pages must rebuild
    assert int(d["env"]["RUN_MINUTES"]) * 60 + 15 * 60 <= d["jobs"]["check"]["timeout-minutes"] * 60


@pytest.mark.parametrize("day,first,last,n", [
    ("2026-07-07", "10:00:20", "15:30:50", 134), ("2026-12-08", "10:00:20", "15:30:50", 134),
    ("2026-03-09", "10:00:20", "15:30:50", 134),                  # Monday after the DST switch
    ("2026-11-27", "10:00:20", "12:55:50", 72),                   # half day: nothing at/after 13:00
    ("2026-07-03", None, None, 0), ("2026-07-04", None, None, 0), ("2025-01-09", None, None, 0)])
def test_loop_check_times(day, first, last, n):
    import gate
    import datetime as dt
    ts = gate.check_times(dt.date.fromisoformat(day))
    assert len(ts) == n
    if n:
        assert ts[0].strftime("%H:%M:%S") == first and ts[-1].strftime("%H:%M:%S") == last
        assert {t.second for t in ts} == {20, 50}


def test_loop_next_check_and_end_of_day():
    import gate
    T = lambda s: pd.Timestamp(s, tz=ET).to_pydatetime()  # noqa: E731
    assert gate.next_check(T("2026-07-07 08:17")).strftime("%H:%M:%S") == "10:00:20"
    assert gate.next_check(T("2026-07-07 10:00:20")).strftime("%H:%M:%S") == "10:00:50"
    assert gate.next_check(T("2026-07-07 10:03")).strftime("%H:%M:%S") == "10:05:20"
    assert gate.next_check(T("2026-07-07 15:30:50")) is None                      # done for today: the run idles
    assert gate.next_check(T("2026-07-10 16:30")) is None                         # Friday evening
    assert gate.next_check(pd.Timestamp("2026-07-07 14:00:00", tz="UTC").to_pydatetime()).strftime(
        "%H:%M:%S") == "10:00:20"                                                 # any input zone


def test_loop_checks_reach_every_decision():
    """Every decision bar (10:00..15:30, before the close) gets two checks within a minute of its close."""
    import datetime as dt
    import gate
    import market_calendar
    for day in ("2026-07-07", "2026-11-27", "2026-12-24", "2026-03-09"):
        d = dt.date.fromisoformat(day)
        ts = [pd.Timestamp(t) for t in gate.check_times(d)]
        bounds = market_calendar.session_bounds(d)
        bars = [x for x in pd.date_range(f"{day} 10:00", f"{day} 15:30", freq="5min", tz=ET) if x < bounds[1]]
        for b in bars:
            assert sum(pd.Timedelta(0) < t - b <= pd.Timedelta(minutes=1) for t in ts) == 2, b
        assert all(t < bounds[1] for t in ts)


def test_gate_works_without_pandas(tmp_path):
    """On the bare runner python3 there is no pandas: the gate must still work."""
    import sys
    code = ("import sys; sys.modules['pandas'] = None; sys.path.insert(0, %r); import gate, datetime as dt; "
            "print(len(gate.check_times(dt.date(2026, 7, 7))), len(gate.check_times(dt.date(2026, 7, 3)))); "
            "gate.main(['--next-check'])"
            % str(Path(main.__file__).resolve().parent))
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    lines = p.stdout.splitlines()
    assert lines[0] == "134 0"
    assert lines[1] == "none" or lines[1].isdigit()


@pytest.mark.parametrize("gate_out,dow,chain", [
    ("error", 3, "true"),      # a gate.py crash falls back to a 5-min grid and still hands over (main.py guards closed markets)
    ("later", 3, "true"),      # the gate says checks are left after this run's time: the next run takes over
    ("later", 6, "true"),      # weekends too: the chain runs around the clock, GitHub's schedule is too unreliable to restart it
    ("none", 3, "true"),       # nothing left today: idle until the run's time is up, then hand over
])
def test_loop_always_hands_over(tmp_path, gate_out, dow, chain):
    """Run the real loop step (sh) with RUN_MINUTES=0, so the first next-check is past the run's end."""
    sh = _tool("sh") or _tool("bash")
    if not sh:
        pytest.skip("needs sh")
    gate_stub = {"error": "echo 'Traceback: boom' >&2; return 1",
                 "later": 'echo $(( $(command date +%s) + 120 ))',
                 "none": "echo none"}[gate_out]
    stubs = ("python3() { %s; }\n"
             "python() { echo MAIN_RAN; }\n"
             "date() { if [ \"$1\" = \"+%%u\" ]; then echo %d; else command date \"$@\"; fi; }\n") % (gate_stub, dow)
    script = tmp_path / "loop.sh"
    script.write_text(stubs + _step_script(WF / "spy_bot.yml", "RUN_MINUTES * 60"), newline="\n")
    out = tmp_path / "gh_output"
    env = dict(os.environ, RUN_MINUTES="0", GITHUB_OUTPUT=str(out),
               PATH=os.pathsep.join([str(Path(sh).parent), os.environ.get("PATH", "")]))
    p = subprocess.run([sh, "-e", str(script)], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "MAIN_RAN" not in p.stdout
    assert out.read_text().splitlines()[-1] == f"chain={chain}", p.stdout + out.read_text()


@pytest.mark.parametrize("day", ["2026-03-06", "2026-03-09", "2026-07-07", "2026-11-02", "2026-12-08"])
def test_fast_cron_twins_exactly_one_morning_job(day):
    crons = workflow_crons(WF / "spy_bot_fast.yml")
    assert len(crons) == 2
    starts = [main.cron_start_et(c, pd.Timestamp(f"{day} 15:00", tz="UTC")) for c in crons]
    assert sum(s.hour == 9 for s in starts) == 1, starts
    good = [s for s in starts if s.hour == 9][0]
    assert good.strftime("%H:%M") < "10:00"


def test_fast_job_wrong_twin_exits_without_fetching(monkeypatch):
    import data
    calls = []
    monkeypatch.setattr(data, "fetch_context", lambda now: calls.append(now))
    n = main.run_day(now_fn=lambda: pd.Timestamp("2026-07-07 10:46", tz=ET), sleep_fn=lambda s: None,
                     schedule="45 14 * * 1-5")
    assert n == 0 and not calls


def _git_env(tmp_path):
    git, sh = _tool("git"), _tool("sh") or _tool("bash")
    if not git or not sh:
        pytest.skip("needs git and sh")
    env = dict(os.environ, BRANCH="main", LOG_FILE=".bot_state/alerts_log.csv",
               PATH=os.pathsep.join([str(Path(git).parent), str(Path(sh).parent), os.environ.get("PATH", "")]),
               GIT_CONFIG_GLOBAL=str(tmp_path / "gitconfig"), GIT_CONFIG_NOSYSTEM="1")
    (tmp_path / "gitconfig").write_text("[init]\n\tdefaultBranch = main\n[core]\n\tautocrlf = false\n")
    return git, sh, env


@pytest.mark.parametrize("workflow", ["spy_bot.yml", "spy_bot_fast.yml"])
def test_daily_log_commit_step(tmp_path, workflow):
    git, sh, env = _git_env(tmp_path)
    run = lambda *a, cwd: subprocess.run(a, cwd=cwd, env=env, check=True, capture_output=True, text=True)  # noqa: E731
    origin, work = tmp_path / "origin.git", tmp_path / "work"
    run(git, "init", "--bare", "-b", "main", str(origin), cwd=tmp_path)
    run(git, "clone", str(origin), str(work), cwd=tmp_path)
    (work / "README.md").write_text("bot\n")
    run(git, "add", "README.md", cwd=work)
    run(git, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "init", cwd=work)
    run(git, "push", "origin", "HEAD:main", cwd=work)

    (work / ".bot_state").mkdir()
    log = work / ".bot_state" / "alerts_log.csv"
    log.write_text("sent_at,kind\n2026-12-08T10:00:04,opening_drive\n", newline="\n")
    script = tmp_path / "step.sh"
    script.write_text(_step_script(WF / workflow, "git add"), newline="\n")

    def step():
        return subprocess.run([sh, "-e", str(script)], cwd=work, env=env, capture_output=True, text=True)

    p1 = step()
    assert p1.returncode == 0, p1.stderr
    log.write_text(log.read_text() + "2026-12-08T12:45:04,od_failure\n", newline="\n")
    p2 = step()
    assert p2.returncode == 0, p2.stderr
    p3 = step()  # nothing new: no commit
    assert p3.returncode == 0 and "No new alerts" in p3.stdout, p3.stdout + p3.stderr
    pushed = subprocess.run([git, "--git-dir", str(origin), "log", "--format=%s", "main"],
                            env=env, capture_output=True, text=True).stdout.splitlines()
    assert sum(m.startswith("Update alert log") for m in pushed) == 2, pushed
    content = subprocess.run([git, "--git-dir", str(origin), "show", "main:alerts_log.csv"],
                             env=env, capture_output=True, text=True).stdout.splitlines()
    assert content == ["sent_at,kind", "2026-12-08T10:00:04,opening_drive", "2026-12-08T12:45:04,od_failure"]


def test_loop_waits_out_its_time_before_handing_over(tmp_path):
    """15 Dec 2026: with the first check after the run's end, runs handed over at once and the
    chain restarted ~200 times in an hour. A run must use its full time before starting the next."""
    sh = _tool("sh") or _tool("bash")
    if not sh:
        pytest.skip("needs sh")
    gate_stub = 'echo $(( $(command date +%s) + 7200 ))'      # first check 2 h away, run time 1 h
    stubs = ("python3() { %s; }\n"
             "python() { echo MAIN_RAN; }\n"
             "sleep() { echo \"SLEPT $1\"; }\n") % gate_stub
    script = tmp_path / "loop.sh"
    script.write_text(stubs + _step_script(WF / "spy_bot.yml", "RUN_MINUTES * 60"), newline="\n")
    out = tmp_path / "gh_output"
    env = dict(os.environ, RUN_MINUTES="60", GITHUB_OUTPUT=str(out),
               PATH=os.pathsep.join([str(Path(sh).parent), os.environ.get("PATH", "")]))
    p = subprocess.run([sh, "-e", str(script)], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stdout + p.stderr
    slept = sum(int(x.split()[1]) for x in p.stdout.splitlines() if x.startswith("SLEPT"))
    assert slept >= 60 * 60 - 5, p.stdout                 # waited (about) the run's full 60 minutes
    assert out.read_text().splitlines()[-1] == "chain=true"
