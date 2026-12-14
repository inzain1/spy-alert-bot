"""Replay benchmark for the SPY alert bot. See replay.py (CLI) and bench/README section in TOOLS.md.

Modules here must NOT import the bot's own modules at import time: the runner
loads a specific code version (baseline export or working tree) by putting its
directory first on sys.path, then importing `main` from there.
"""
