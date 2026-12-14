Read the long-horizon skill end to end: that's your workflow.

Our goal is to audit inzain1/spy-alert-bot for functionality and accuracy, then turn it from a very basic rule-based bot into one that sends fewer, stronger and more accurate Discord alerts for SPY moves that matter to a trader of 0DTE and short-dated SPY options, built on more and longer data and proven by backtest.

## 1. Success
- The experiential test: I read the Discord alerts during a US trading session, and each one is a setup I'd want to act on with 0DTE or short-dated options: a clear direction and a move big enough to matter for an option, not noise. The backtest report shows the new version beats the current one on historical data it was not tuned on.
- NOT evidence of success:
  - passing unit tests
  - more alerts, or more indicators in the code
  - a backtest that can see future bars, is tuned and scored on the same period, or covers only a short stretch of history
  - a high hit rate on moves too small to pay for an option
  - a backtest whose signal code differs from what the live bot runs
  - a paid data source that "has more fields" without a measured gain
- Finish line (provisional, may be steered): the audit report exists, every must-have in §2 works on the run branch, the improved version beats the current one out of sample under the decision rule in §4, and the critic agrees.
- Good enough: once remaining gains are small or only show up in one stretch of history, stop.

## 2. Scope and priorities
- Must-have behaviours:
  1. An audit of the current bot: what is broken, wrong or weak in its data, calculations, signals and scheduling, each point with evidence.
  2. Fewer, stronger signals. Each alert shows its direction and how strong it is.
  3. More and longer data. Which data and how much history is decided during plan execution.
  4. A backtest I can rerun myself that compares the current version with the new one.
- Out of scope: placing trades or connecting to a broker; buying any data subscription; moving alerts away from Discord.
- Goal order when they conflict: signal quality over number of alerts over cost.
- Hard constraints:
  - The bot keeps running free on GitHub Actions and keeps alerting in Discord.
  - Paid market data up to about $30/month is allowed if it is clearly worth it. The run researches and recommends; I buy and set up any subscription myself. The bot must keep working on free data until I do.
  - Work on a separate branch. The live bot on `main` stays untouched; I decide when the new version replaces it.
  - Never post to the live Discord channel.

## 3. Sources and data
- Read: the whole repo, including its README, config, tests, workflows, backtest script and the logs and stats files it keeps. Its existing rules, thresholds and README claims are hypotheses to check, not facts.

## 4. Direction
- The real benchmark: the bot on the code path the scheduled GitHub Actions workflow runs, producing the alerts it would send, plus the backtest over that same code. Not a separate notebook or strategy script.
- Questions to pursue:
  - Is the current bot correct and reliable as it runs?
  - Which of its signals, and which new ones, actually predict moves that matter for 0DTE and short-dated options, and which are noise?
  - Which data (free, or paid up to about $30/month) would make signals stronger, and is it worth its price?
  - Whether to fix, retune, replace or remove existing signals is decided during plan execution, and may pivot on evidence.
- Decision rule:
  - A signal change is accepted when it improves out-of-sample backtest results against the current version on what matters to an options trader (size of the move in the alert's direction, how often it is right, how many alerts are false), without breaking the hard constraints in §2.
  - A bug fix that makes the bot correct is accepted even if backtest numbers drop. Log the drop.
  - A paid data source goes into QUESTIONS.md as a recommendation with its price and the measured gain. Never buy anything.

## 5. Verification
- Must-fail cases: a backtest that uses information from after the alert bar; an alert sent when the market is closed; repeat alerts for the same setup inside the cooldown; an alert sent from a failed or stale data fetch.
- Critic persona: an experienced intraday SPY options trader who asks "would I act on this alert?", together with a skeptical quant who checks the backtest for look-ahead and overfitting.

## 6. Resources and settings
- Usage and money (provisional, may be steered): no more than about a third of my weekly usage. No spending.
- Execution: the sandbox is this repo's working copy. No pushing to GitHub.

## 7. Outputs
- Milestones:
  1. The audit report, in plain language, with what to fix first.
  2. The first improved version, with the backtest comparison against the current one.
- Final deliverable: one clean best version on the run branch, with FINAL.md explaining in plain steps how to switch the live bot over, what changed and why, and the data recommendation with its price.
- Run name: spy-alert-bot-upgrade, used for the run directory and the branch
- Autonomy: You run autonomously. Don't wait for me and don't ask for go-aheads. Put questions in QUESTIONS.md with what they block and your default, take the default, and continue. Restarting interrupted jobs is always allowed. Push-notify me only when progress is truly blocked behind me. I answer in QUESTIONS.md or by message.
