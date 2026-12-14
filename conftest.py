"""
pytest setup shared by every test.

- Each test runs with its working directory set to a fresh temp folder, so the
  bot's relative-path files (state.json, alerts_log.csv) are created and deleted THERE,
  never in the repo.
- DISCORD_WEBHOOK_URL is forced empty: tests can never post to Discord.
- `--code-dir DIR` runs the bot-level tests against another code version (e.g.
  a `git archive` export of `main` under .replay_cache/code/) -- used to show
  that the must-fail tests really fail on the old code.
"""
import os
import sys
from pathlib import Path

import pytest

os.environ["DISCORD_WEBHOOK_URL"] = ""


def pytest_addoption(parser):
    parser.addoption("--code-dir", default=None,
                     help="import the bot modules from this directory instead of the repo")


def pytest_configure(config):
    code_dir = config.getoption("--code-dir")
    if code_dir:
        # pytest re-inserts the repo root at sys.path[0] while collecting, so
        # import the bot modules NOW, from code_dir, and let sys.modules keep them.
        import importlib
        code = Path(code_dir).resolve()
        sys.path.insert(0, str(code))
        # Every bot module present in code_dir (incl. market_calendar) comes from there.
        for name in ("config", "market_calendar", "data", "indicators", "signals", "backtest", "alerts",
                     "tracker", "main", "gate"):
            if not (code / f"{name}.py").exists():
                continue
            mod = importlib.import_module(name)
            assert Path(mod.__file__).resolve().parent == code, (name, mod.__file__)
        print(f"[conftest] bot modules imported from {code}")


@pytest.fixture(autouse=True)
def _isolated_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "")
    import config
    monkeypatch.setattr(config, "DISCORD_WEBHOOK_URL", "", raising=False)
    yield
