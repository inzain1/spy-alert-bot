# QUESTIONS — open these first on every check-in

## Q1 — 2026-12-09 19:15 local — DEFAULTED
**Question:** Python is not installed on this machine (only the Microsoft Store alias). OK to install Python 3.12 user-scope via winget?
**Blocks:** running the bot, tests and backtests locally.
**Default if no answer:** installed it (free, user scope, uninstall via "Apps" settings) — taken now.
**Answer:**
**Applied:** 2026-12-09 – winget install Python.Python.3.12 --scope user

## Q2 — 2026-12-09 19:15 local — DEFAULTED
**Question:** `git` is not on PATH; the run uses GitHub Desktop's bundled git (`%LOCALAPPDATA%\GitHubDesktop\app-3.7.1\resources\app\git\cmd\git.exe`). Fine?
**Blocks:** nothing.
**Default if no answer:** use the bundled git; commit locally on branch `spy-alert-bot-upgrade` only, never push.
**Answer:**
**Applied:** 2026-12-09 – branch created from plan-spy-alert-bot-upgrade

## Q5 — 2026-12-09 22:10 local — OPEN (non-blocking)
**Question:** The honest research result so far is that only a few setups beat a coin flip on 2011–2024 data, and the strong ones come about once every 3–5 sessions (mostly at 10:00 or 10:30 ET). Are you OK with a bot that is silent on most days? Or do you also want a short daily "no setup / big-move day expected" note in Discord?
**Blocks:** nothing. More research for strong setups later in the day is running now.
**Default if no answer:** quality first (PLAN goal order): only real setups are sent, with no daily note.
**Answer:** 2026-12-09 19:56 (user, relayed via Claude chat): I'd like it to be more frequent, a few alerts per day for example. Once every 3–5 working days is significantly too low; there's a lot going on often.
**Applied:** 2026-12-09 23:30 – target changed to ~2–4 alerts/session with strength tiers; research round 3 launched; see PROGRESS standing instructions.

## Q4 — 2026-12-09 21:00 local — OPEN (non-blocking)
**Question:** Would you create a FREE Alpaca account (email only, no payment) and put the API key/secret in `.env` (gitignored) locally? It gives real SPY 1-minute bars with volume back to 2016 for the backtest. The live bot would not need it.
**Blocks:** nothing. Without it, the long backtest uses a free no-account 1-minute S&P 500 history (2010–2026, no volume), and the volume-based signals are checked on yfinance hourly bars (about 2.9 years) and 5-minute bars (60 days).
**Default if no answer:** proceed without Alpaca (taken now). If a key appears later, re-run the final comparison on it.
**Answer:** 2026-12-09 19:56 (user, relayed via Claude chat): Yes, I'll create a free Alpaca account and put the key in .env.
**Applied:** 2026-12-09 23:45 – key present (APCA_API_KEY_ID/APCA_API_SECRET_KEY), smoke-tested OK (SIP 1m 2016 with volume/vwap); R3 told to use it for 2016–2024; final holdout comparison will use Alpaca SPY 2025–2026 as primary. Earlier: 23:30 – .env not present yet; R3 uses Alpaca if the key appears (expected names ALPACA_API_KEY / ALPACA_SECRET_KEY), else continues on CFD + yfinance.

## Q3 — 2026-12-09 20:15 local — OPEN (non-blocking)
**Question:** Does Discord really get dozens of alerts per session today, and are the scheduled "SPY alert bot" Actions runs green? Is the repo public or private?
**Blocks:** nothing; it calibrates the audit. If private, ~96 runs/day × ~1 min could use up the 2,000 free Actions minutes per month, which affects how often the new bot may run.
**Default if no answer (Q3):** assume public (unlimited free minutes), and design the new bot to stay well within 2,000 minutes per month anyway.
**Answer:** 2026-12-09 19:56 (user, relayed via Claude chat): Yes, Discord gets alerts every 5 minutes during trading hours. The repo is private (inzain1/spy-alert-bot is listed as private on GitHub).
**Applied:** 2026-12-09 23:30 – 2,000 Actions min/month treated as a hard budget; see Q6.

## Q6 — 2026-12-09 23:30 local — OPEN (non-blocking)
**Question:** Because the repo is private, GitHub gives 2,000 free Actions minutes a month. Watching the whole session with a job that runs all day would cost about 7,000–8,000 minutes a month. Options: (a) make the repo public (unlimited free minutes; the webhook stays a secret, but your code and alert log become visible); (b) a self-hosted runner on your PC (free, but only works while the PC is on); (c) stay private on a budget schedule (short runs every ~10 minutes, about 700–1,000 minutes a month, alerts arrive a few minutes later).
**Blocks:** nothing. It decides how fast alerts arrive, and speed matters for the strongest setups.
**Default if no answer:** (c) a budget schedule that stays within 2,000 minutes. The bot will support a fast mode, so you can switch to (a) or (b) later by changing one setting.
**Answer:** 2026-12-11 (user, chat): the repo is now public; main's old bot runs as a self-restarting 5-min loop; design the new bot's trigger the same way and drop the 2,000-minute limit.
**Applied:** 2026-12-11 – W3 told: loop trigger as default, budget dropped.
