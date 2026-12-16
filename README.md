# SPY Alert Bot

## Real-time mode (live since December 2026)

The bot now checks SPY after **every 1-minute bar** from 9:31 to the close and posts to
Discord the moment a bullish or bearish trigger fires, the way chart-alert tools do:

| Trigger | Fires when a 1-minute bar closes... | 2025-26 hit rate |
|---|---|---|
| Opening range breakout / breakdown | above the first 15 minutes' high / below their low | 55% / 50% |
| Broke above yesterday's high / below yesterday's low | through yesterday's high / low | 45% / 55% |
| Reclaimed VWAP / Lost VWAP | back across VWAP after 15+ minutes on the other side | 43% / 42% |
| Volume surge | with 3x the last 20 minutes' volume and a strong bar | 53% |
| Fast move | after SPY moved 0.25%+ in 5 minutes | 53% |
| Exhaustion at the high / low | below the last two bars' lows (above their highs) right after a new high (low) of the day made on fading volume (last 10 minutes under 70% of the 20 before) | 52% / 54% |
| Up / Down 0.5% from open, Up / Down 1% from open | once each per day, when SPY is that far from today's open | 51% / 54%, 54% / 51% |
| New high / New low of the day | through the day's high (low) after it held for 20+ minutes (from 10:00) | 46% / 51% |

Hit rate = how often SPY then moved +0.2% in the alert's direction before 0.2% the other
way (a coin flip is 50%), on Alpaca SPY 1-minute bars (2025 used to design, 2026 untouched
until one final test). About **5.9 alerts a day**, on every trading day; overall 51.3%. The "from open" and "new high/low of the day" alerts were added on 15 Dec 2026 so slow, steady moves are reported too.
Each alert shows its own number. It describes a move as it happens; it does not predict it.

- Code: `rt_signals.py` (triggers, shared by live and backtest), `realtime.py` (live),
  `rt_research.py` (backtest), `test_realtime.py`. Limits: at most 10 alerts a day, 10
  minutes between alerts in the same direction.
- Data: Alpaca's **free** plan. Today's bars come from the real-time IEX feed (one
  exchange; prices can differ slightly from the full market); yesterday's high/low from
  the full-market daily bar. Full real-time market data is Alpaca's $99/month plan.
- Needs three repo secrets: `DISCORD_WEBHOOK_URL`, `APCA_API_KEY_ID`, `APCA_API_SECRET_KEY`.
  Without the Alpaca ones the bot posts one warning a day and sends no alerts.

**Live score.** Each alert is scored the same way as the backtest (`rt_signals.resolve`):
win if SPY moves +0.2% in its direction before 0.2% against within 60 minutes, loss if the
other way, flat if neither (counts half). Results go to `results_log.csv`; after the close
the bot posts one Discord summary for the day with the running live score, and the
dashboard (`docs/index.html`, GitHub Pages) shows ✅ / ❌ / ➖ per alert and the live score.

The rest of this README describes the earlier 5-minute version (still in the repo).

---

A free bot that posts a few "SPY is moving" notes per day to Discord, for 0DTE options
traders. It runs on GitHub Actions and reads free Yahoo Finance data. It does not place
trades and does not read option chains. Each alert says which way SPY is moving, how far
it is from the open, which rule fired, and the **move size** (LOW / MEDIUM / HIGH): how
big SPY's swings have typically been in the next 60 minutes at that volatility level.
It does **not** predict direction: in a one-shot out-of-sample test (2025-26) no rule beat
a coin flip on direction (see "Out-of-sample result").

The rules were chosen in research on 2011-2024 data (SPX CFD 1-minute bars, plus
real SPY bars for 2016-2024) and frozen before the 2025-26 holdout. That holdout has
now been used once and is spent: do not tune the rules on 2025+ data.

## What the alerts mean

**Move size** is the strength mark. It comes from ATR14% (the mean daily true range of the
last 14 sessions, as % of price): LOW is under 1.1%/day, MEDIUM 1.1-1.5%, HIGH over 1.5%.
It says how big the swings are likely to be, in both directions. It is not confidence in
the direction. Mean high-to-low range over the 60 minutes after an alert, as % of price:

| move size | ATR14%/day | 60-min range, 2022-24 (SPX CFD replay) | 60-min range, 2025-26 holdout (real SPY) |
|---|---|---|---|
| LOW | < 1.1 | 0.34% (n 500) | 0.33% (n 497) |
| MEDIUM | 1.1-1.5 | 0.45% (n 264) | 0.49% (n 270) |
| HIGH | > 1.5 | 0.68% (n 423) | 0.78% (n 177) |

The tier cuts were pre-registered; the holdout only checked them. They ordered the
realized range in both periods.

**Rules.** Each alert names the rule that fired. The rules come in three internal
families (A, B, C). The family decides which rule wins when two fire on the same bar; it is
not a strength ranking. Direction record against a coin flip at the same minute ("+0.3%
touched before -0.3%, by the close", in percentage points):

| family | rules | 2022-24 research (SPX CFD; real SPY) | 2025-26 holdout (real SPY, one shot) |
|---|---|---|---|
| A | opening drive (10:00/10:30), opening-drive failure (reversal, to 14:00) | +8.8 (SE 4.1); +4.3 | **-2.4** (SE 3.9) |
| B | trend-day continuation (11:00-14:30) | +5.3 (SE 3.4); +7.1 | **-4.8** (SE 3.3) |
| C | 7 smaller setups (round levels, prior-day high/low, pullbacks, ...) | +0.8 (SE 1.9); +1.1 | **-2.3** (SE 2.0) |

The research numbers did not hold up: out of sample every family was at or below a coin
flip. About 130 rule variants were tried on 2022-24, so those numbers were inflated by
selection.

- **Opening drive (A).** At the 10:00 bar close (else 10:30), SPY has moved at least
  0.35 x ATR14% from the 09:30 open. It needs the prior VIX close above 15; at or below
  15 the same setup is a family C rule.
- **Opening-drive failure (A).** After an opening-drive alert, the first 5-minute close
  back through the open by 0.15 x ATR, up to 14:00. Rare (about one session in 30).
- **Trend continuation (B).** On a day with prior VIX above 15, at 11:00, 11:30, ...
  14:30, SPY is at least 0.5 ATR from the open and in the outer quarter of the day's range.
  It is skipped if it repeats an opening-drive alert in the same direction.
- **Family C.** Seven smaller setups. They make up more than half of the alerts. Turn
  them off with `TIER_C_ENABLED=false` (repo variable or env).

**Limits.** At most 8 alerts a day and at least 15 minutes between alerts (the
failure reversal is exempt), and round-number crosses at every $1 level. Nothing about a bar
after 15:30. These were raised on 2026-12-14 (from 4 a day, 30 minutes and $2.50 levels) to send
more alerts: on Sep-Dec 2026 bars that is about 3.4 alerts a day instead of 2.1, with alerts on
91% of days, and no change in accuracy (near a coin flip either way). With the earlier limits,
in the 2025-26 holdout the bot sent 1.97 alerts per session (0.81 of them family A/B); with `TIER_C_ENABLED=false` it
sent 0.91 (a few more A/B alerts get through when C alerts no longer take the cooldown).
Trend days often hit the cap; quiet days get nothing. Low-VIX days (prior close of 15 or
less) get family C only.

**0DTE reality check.** An approximate Black-Scholes estimate of a 0DTE at-the-money
option (IV = prior VIX close, $0.02 spread) lost money on average for every rule family.
Read the alerts as "SPY is moving, and this is how big moves are today", not as "buy 0DTE
premium now".

Example alerts. These are rendered by the real `alerts.format_message` from three
2025-26 holdout alerts, one per move size
(`.long-horizon/spy-alert-bot-upgrade/w4/render_examples.py`); the last line of each is
the Discord embed footer:

```
**SPY moving DOWN | -0.68% from open | move size HIGH | Opening drive | 10:30 ET**
Move: 581.89 at the 10:30 bar close, -0.68% from today's open 585.87 (-0.43 x ATR14)
Move size: HIGH = ATR14 over 1.5%/day (today 1.58%). Prior VIX close 17.7.
Typical next-60-min range (high minus low), LOW/MEDIUM/HIGH: 0.34/0.45/0.68% before 2025 (2022-24 replay, SPX CFD); 0.33/0.49/0.78% in 2025-26 (real SPY). Both ways; not a direction call.
Rule: Opening drive (family A). SPY moved down from the open into 10:30 by at least 0.35 x ATR14.
Watch: a close back through today's open by 0.15 ATR before 14:00 sends a reversal alert.
No direction edge out of sample (2025-26): this describes the move, it does not predict it. These alerts did no better than a coin flip at the same minute.
0DTE reality check: a rough at-the-money 0DTE option estimate (Black-Scholes, IV = VIX) lost money on average for every rule family; premium decay and the spread ate it.
[footer] Not financial advice. Rule: opening_drive: -0.68% from the open (-0.43 x ATR14 1.58%), prior VIX 17.7

**SPY moving DOWN | -0.83% from open | move size MEDIUM | Trend-day continuation | 12:30 ET**
Move: 584.49 at the 12:30 bar close, -0.83% from today's open 589.38 (-0.64 x ATR14)
Move size: MEDIUM = ATR14 1.1-1.5%/day (today 1.30%). Prior VIX close 17.4.
Typical next-60-min range (high minus low), LOW/MEDIUM/HIGH: 0.34/0.45/0.68% before 2025 (2022-24 replay, SPX CFD); 0.33/0.49/0.78% in 2025-26 (real SPY). Both ways; not a direction call.
Rule: Trend-day continuation (family B). Trend day: SPY is at least 0.5 x ATR14 from the open and near the low of its range.
No direction edge out of sample (2025-26): this describes the move, it does not predict it. These alerts did no better than a coin flip at the same minute.
0DTE reality check: a rough at-the-money 0DTE option estimate (Black-Scholes, IV = VIX) lost money on average for every rule family; premium decay and the spread ate it.
[footer] Not financial advice. Rule: trend_continuation: -0.83% from the open (-0.64 x ATR14 1.30%), prior VIX 17.4

**SPY moving DOWN | +0.51% from open | move size LOW | Round-number level cross | 10:55 ET**
Move: 602.31 at the 10:55 bar close, +0.51% from today's open 599.25 (+0.47 x ATR14)
Move size: LOW = ATR14 under 1.1%/day (today 1.09%). Prior VIX close 16.0.
Typical next-60-min range (high minus low), LOW/MEDIUM/HIGH: 0.34/0.45/0.68% before 2025 (2022-24 replay, SPX CFD); 0.33/0.49/0.78% in 2025-26 (real SPY). Both ways; not a direction call.
Rule: Round-number level cross (family C)
No direction edge out of sample (2025-26): this describes the move, it does not predict it. These alerts did no better than a coin flip at the same minute.
0DTE reality check: a rough at-the-money 0DTE option estimate (Black-Scholes, IV = VIX) lost money on average for every rule family; premium decay and the spread ate it.
[footer] Not financial advice. Rule: round_level: +0.51% from the open (+0.47 x ATR14 1.09%), prior VIX 16.0
```

## How it runs (GitHub Actions)

The repo is public, so Actions minutes are free. GitHub's own schedule fires too
rarely on this repo for short intervals, so the default is a self-restarting loop.
All run models call the same code (`main.py`, one check = `main.run_once`).

- **Loop mode (default, `.github/workflows/spy_bot.yml`).**
  - One run stays alive for up to ~5h40m. It checks 20 s and 50 s after every
    5-minute bar close from 10:00 to 15:30 ET (`gate.py --next-check`). Yahoo's
    5-minute data runs ~20 s behind; a bar still missing at +20 s is decided at
    +50 s. A bar that was already decided is never decided again.
  - When the ~5h40m are used up, the run saves its state and starts the next run
    (`gh workflow run`), but only if `gate.py` said checks are left today, and never on
    a weekend (ET). When no check can alert any more today (after 15:30, a half day's
    13:00 close, holidays, weekends), the run ends without starting another.
  - If `gate.py` fails, that run falls back to checking every 5 minutes (`main.py`
    still refuses to alert outside the session) and does not start a next run.
  - A backup schedule (hourly, 13:17-20:17 UTC on weekdays, both DST offsets) starts
    the chain each morning and restarts it if a run ever breaks. A run that starts
    before 10:00 ET sleeps until the first check.
  - Only one checker: while an older run is in progress or queued, a new run waits up
    to 3 minutes (so a finishing run can hand over), then exits.
  - Bars that closed more than 10 minutes ago are skipped, so it never sends a stale
    alert.
  - Cost: free on a public repo; about 6-8 runner hours per trading day.
- **Budget cron mode (archived, `archive/workflows/spy_bot_budget_cron.yml`).** Short
  cron checks every 10 minutes, for a PRIVATE repo's 2,000 free minutes a month
  (~770 minutes a month). In a replay on 2022-2024 CFD data, GitHub's random lateness
  (0-10 minutes) and 10% dropped runs cut its direction record from +2.6 points over a
  coin flip to +0.1, which is one reason the loop is the default.
- **Fast mode (optional, `.github/workflows/spy_bot_fast.yml`).** One job per day that
  sleeps until each bar closes. Superseded by the loop; kept as an alternative.

**State.** The day's state lives in the Actions cache, not in git. It records which
bars were decided and which alerts were sent, so a re-run never re-sends. Each run
restores it at the start and saves it at the end, before the next run starts, and
`main.py` writes it to disk before every Discord post. The alert log
(`alerts_log.csv`) is committed at most once per run, only if it has new rows. If the
cache is ever evicted, the next run only sees fresh bars (10-minute limit), so at
worst one alert can repeat.

**Safety.**
- No alerts on weekends, NYSE holidays, outside regular hours, or after a half
  day's 13:00 close.
- No alerts from a failed, empty or stale Yahoo response (5-minute bars, SPY daily or
  ^VIX daily).
- No alerts about an old bar, and only bars that have closed are used.

Tests for all of these are in `test_must_fail.py`.

## Setup

1. Create a Discord webhook (Server Settings -> Integrations -> Webhooks) and add it
   as the repo secret `DISCORD_WEBHOOK_URL`.
2. Push the repo; the loop workflow starts on its backup schedule. Actions -> "SPY
   alert bot" -> Run workflow starts it by hand.

Try it locally without posting anything. Replay a past day on a simulated clock; the
exact Discord text is printed:

```
pip install -r requirements.txt
python main.py --dry-run-at "2026-12-08 09:31"            # loop-mode checks, Yahoo data (last 60 days)
python main.py --dry-run-at "2026-12-08 09:31" --fast     # fast mode
python main.py --dry-run-at "2026-12-08 09:31" --offline  # use the local bar store
```

## Adding or changing rules

Rules live in `signals.py` as small classes. Each has a `name`, a `tier` and a
`candidates(day)` method that returns `(bar index, direction)` pairs. It may use only
bars up to that index. `config.SIGNALS` lists the active rules by name. A new rule is
one class plus one entry in `RULES`. Re-check any change with the replay benchmark
before trusting it, on data the rules were not chosen on, and score it against a coin
flip at the same minute (raw hit rates mostly measure volatility).

## Replay benchmark (old vs new, same data)

`replay.py` runs any git version of the bot through its real code path. It uses
simulated time, point-in-time Yahoo-style data, the version's own cron schedule and
a fake Discord sender. It then scores every alert.

```
python replay.py compare --name my_run --holdout \
    --configs baseline=main:persist:loop candidate=WORKTREE:persist:loop
```

- Report: `.replay_cache/export/my_run/report.md`.
- What it reports:
  - per period: DESIGN 2011-2021, VALIDATE 2022-2024, HOLDOUT 2025 onward;
  - candidate minus baseline on the same sessions, with session-bootstrap CIs;
  - hit/miss vs a coin flip, 60-minute and to-close moves;
  - entry-delay sensitivity (0/1/5/10 min);
  - an approximate 0DTE option P&L.
- Lateness options: `--jitter-sec`, `--drop-frac` (GitHub's random lateness and
  dropped scheduled runs).
- Run models: `:loop` (default workflow; `--restart-gap-sec` = checks lost each time a
  ~5h40m run hands over), `:budget` (archived cron), `:fast`.
- Bot settings per config: `label=REF:persist:loop@TIER_C_ENABLED=false` replays
  the family A+B-only variant.
- The manual "SPY replay comparison" workflow runs the same thing on Actions and
  uploads the report as an artifact.

## Out-of-sample result (2025-01 to 2026-11, run once, 2026-12-11)

The rules were frozen before this test. Real SPY 1-minute bars (Alpaca SIP), 479 sessions,
both bots replayed through their live code in the loop run model, old bot = `main`.

- **Fewer alerts:** 1.97 a session instead of 37 (0.77 false ones instead of 9.1), never
  outside market hours, stale or repeated.
- **No direction edge.** Against a coin flip at the same minute, the new alerts were
  **-2.9 points** (SE 1.6): family A -2.4, B -4.8, C -2.3. The old bot was +0.6, so the new
  bot is 3.5 points worse (95% CI -6.6 to -0.4). Its raw hit rate is higher (33% vs 27%),
  but only because it fires on bigger moves, where a 0.3% touch either way is more likely.
- **Move size works as a size label:** the next-60-min range rose with the tier, LOW
  0.33%, MEDIUM 0.49%, HIGH 0.78%.
- **0DTE option estimate:** negative for every family (-9% to -18% of the premium at a
  60-minute exit).
- The pre-registered test (raw hit rate, false alerts per session, move size) is met by
  the letter, but it does not measure skill; on the skill measure the new bot fails.
- Same picture with simulated GitHub restart gaps, and on the SPX CFD.

Treat the alerts as a quieter feed of "SPY is moving" notes, not as trade signals.

## Limitations

- **Not financial advice. No direction edge.** Out of sample (2025-26) no rule family
  beat a coin flip on direction. The alert describes a move that is under way; it does
  not predict the next one. The move-size tier says how big swings tend to be, both ways.
- **No options data.** The bot gives no strike or contract. Check the chain (spread, IV)
  yourself.
- **yfinance is unofficial and can break, lag or freeze.** The bot then stays silent
  rather than guess.
- **The research mostly used the SPX CFD,** and its pre-2025 direction records were
  inflated by trying many variants on the same years. Only the 2025-26 holdout on real
  SPY is an honest test, and it is now spent; a forward log from December 2026 is the
  next clean test.
