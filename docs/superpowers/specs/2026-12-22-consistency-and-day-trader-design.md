# Consistency testing and a short-term ("day trader") strategy: design

Date: 2026-12-22. Status: approved by the owner on 2026-12-22.

## Intent

The owner wants two things:

1. **A day-trading bot.** In the owner's words: positions are held for "maximum
   2-3 days", and the point is "faster results". More trades mean the backtest
   and the demo account reach a verdict sooner. `ma_cross` #1, now in paper,
   trades about every 10 days, so judging it on the demo takes months.
2. **Better backtesting.** The tool must reject "seasonal fit" algorithms, which
   made their money in one stretch of the market, and keep only consistent ones.
   The owner approved this definition of consistent:
   - Split the history into **calendar quarters**. The strategy must be
     **profitable in at least 60% of them**.
   - **No single quarter supplies more than 30% of the total profit.**
   - **No quarter loses more than 10%.**
   - Results must hold up **in each market type**: uptrend, downtrend and
     sideways, each measured separately.

Order of work: build the consistency tooling first, then the short-term
strategies, judged by it.

## Goals

- **Consistency scorecard** for any backtest run: per-quarter returns and
  per-market-type returns, plus the consistency checks above.
- **Consistency in the search.** A new sweep and walk-forward objective,
  `consistency`, so the parameter search prefers steady parameters rather than
  only rejecting spiky ones afterwards.
- **Luck correction.** A deflated Sharpe ratio that accounts for how many
  parameter sets were tried for the strategy.
- **Parameter-neighbourhood check.** Parameters next to the chosen ones must
  also work.
- **Shuffled-trade (Monte Carlo) drawdown estimate.**
- **The checks join gate G2** (validation to paper), with thresholds in
  `config/default.yaml`. `incubator robustness <version>` prints the full report
  for any version without promoting it.
- **Dashboard view** of the scorecard on the candidate page.
- **Two short-term strategies** on 15m bars. Each has a stop-loss on every trade
  and a **72-hour time stop**, and can go long or short:
  - `day_breakout`: daily range breakout in the trend's direction.
  - `trend_pullback`: buys dips in an uptrend and sells bounces in a downtrend.
- **SOLUSDT data** (1h and 15m since 2022-01-01) added to the recommended set, so
  "works on several symbols" means three markets.

## Non-goals

- 5m or 1m strategies. 15m only; costs grow with frequency.
- Machine learning, order-book data, or new exchanges.
- Combinatorial purged cross-validation. It was considered and dropped: too heavy
  and too hard to read at this data size. See Approaches.
- Gate G3 (paper to live) stays disabled. Live trading stays off.
- Automatically demoting versions that already passed: `ma_cross` #1 stays in
  paper. `incubator robustness 1` shows how it scores now.

## Anti-goals (would be a failure even if it works technically)

- **Overfitting the new checks.** If the new objective can be gamed by trading
  almost never (zero-return quarters, no big quarters), it's useless. The checks
  must count idle quarters as not profitable.
- **Gates no strategy can pass.** If the thresholds reject everything, including
  steady strategies, they need tuning, not loosening by hand per strategy. All
  thresholds live in config.
- **Breaking the paper runner.** A day trader that can't run in the existing
  paper runner, because of restarts or time stops, is a failure.
- **Ignoring costs.** A strategy that only pays before fees and slippage must
  fail. Fees doubled is already a G2 check and stays one.

## Constraints

- The existing architecture stays:
  - Strategies are pure: they take bars and return intents.
  - A causality check runs on every backtest.
  - Registry and gates behave as today.
  - Sweeps run in a process pool.
- The Bybit cost model is as configured today: taker 0.055%, maker 0.02%, 1 tick
  slippage, funding every 8 hours.
- Every position needs a stop-loss. The risk manager rejects orders otherwise.
- Paper runner restarts don't replay history through the strategy, so a strategy
  must not depend on in-memory state that a restart would lose (see "Time stop"
  below).
- Python 3.12 and the current dependencies. Adding a dependency needs the
  owner's OK; nothing below should need one (numpy and pandas suffice).

## Approaches

### Consistency testing

| Approach | Trade-off | Decision |
|---|---|---|
| A. Report and gate only | Cheap, but the search keeps picking the highest-Sharpe parameters (often the luckiest), which the gate then rejects | rejected |
| **B. Consistency all the way through**: scorecard and gate, plus a `consistency` search objective, deflated Sharpe, neighbourhood check, Monte Carlo drawdown | More work, but the search finds steady parameters in the first place and luck is discounted | **chosen** (my call; the owner left the how to me) |
| C. Combinatorial purged cross-validation | Strongest in theory, but slow, complex and hard to explain in a dashboard at ~4 years and 2-3 symbols | rejected |

### Short-term strategy

| Approach | Trade-off | Decision |
|---|---|---|
| **Daily range breakout** (`day_breakout`) | Few, larger moves: fees are a smaller share of each trade | **build** |
| **Trend pullback** (`trend_pullback`) | Trades with the trend, so more trades, each with a defined risk | **build** |
| 15m mean reversion | Typical edges per trade are smaller than the ~0.12-0.15% round-trip cost | rejected |

Building two strategies and letting the gates decide is the incubator's purpose.
If neither passes, that is a valid result, and the report should make clear why.

## Design

### 1. Consistency scorecard (`incubator/evaluation/consistency.py`)

The input is a backtest's equity curve (timestamps and equity), its trades, and
the symbol's candles (for market types). The output is a `Scorecard`:

- **Quarters.**
  - The equity at each calendar quarter boundary (UTC) gives each quarter's
    return and its profit in USDT.
  - A quarter covered by less than half its length (the first and last partial
    ones) is dropped.
  - A quarter with zero or negative return counts as **not profitable**. That
    includes idle quarters with no trades.
- **Checks** (values come from config `gates:`):
  - `profitable_quarters` = profitable quarters / quarters counted. Must be at
    least `g2_min_profitable_quarters` (0.60).
  - `top_quarter_share` = the largest single quarter's profit / total net
    profit. Must be at most `g2_max_quarter_profit_share` (0.30). If total net
    profit is 0 or less, the check fails.
  - `worst_quarter` = the lowest quarterly return. Must be at least
    `g2_worst_quarter` (-0.10).
- **Market types.**
  - Each day is labelled from the **symbol's own price** by its trailing 30-day
    return: above +10% is an uptrend, below -10% a downtrend, otherwise
    sideways. The window and threshold are in config.
  - The strategy's returns are compounded per label.
  - The check, which is **my call on "must hold up"**: in every market type the
    compounded return is at least `g2_min_regime_return` (default -0.02). Every
    market type must have at least 30 days of data to be judged; one with less
    is reported but not judged.
  - Why "not a meaningful loss" rather than "profit in each": a long-only or
    trend strategy that sits flat through a downtrend is behaving correctly, and
    should pass with about 0% there.
- **Where it runs.** At G2, on the **whole history** (tuning period plus
  holdout) with the version's fixed parameters, giving about 15 quarters. The
  report marks the holdout quarters. The holdout is still used only at G2, as
  today. Sweeps never see the holdout.

- **Which symbols** (my call): the scorecard (quarters and market types) runs
  on **every configured symbol** with the same parameters. The check passes when
  the scorecard passes on at least `g2_min_symbols` (2) symbols, **one of them
  the version's own symbol**. This matches the existing "profitable on 2 or more
  symbols" rule. Deflated Sharpe, the neighbourhood check and Monte Carlo run on
  the version's own symbol only, which keeps the cost at about 2 × (number of
  parameters) extra backtests. The dashboard shows one quarterly chart per
  symbol.

### 2. `consistency` objective

This is a new value for `evaluation.objective`, usable by `sweep` and
`walkforward`. It is computed from the quarterly returns of the evaluated window
(tuning data only). The score must:

- rise with the share of profitable quarters and with the median quarterly
  return;
- fall when one quarter dominates the profit;
- treat trading too rarely (below `min_trades`) as unranked, as today.

The exact formula is the builder's call within those rules; document it in the
code and the README. For walk-forward test windows shorter than two quarters,
use monthly buckets instead of quarters.

The default objective becomes `consistency`; `sharpe` stays available.

### 3. Deflated Sharpe ratio

- Use Bailey & López de Prado's deflated Sharpe ratio: the probability that the
  true Sharpe is above zero, after correcting for the number of trials, the
  variance of Sharpe across trials, and the skew and kurtosis of returns.
- **Trials** = every parameter set stored in the registry's sweep points for the
  same strategy, symbol and timeframe. If none are stored (the parameters were
  chosen by hand), trials = 1. Walk-forward per-fold searches are not counted:
  they don't choose the final parameters.
- G2 check: at least `g2_min_deflated_sharpe` (0.90).

### 4. Parameter-neighbourhood check

- For each numeric parameter, run the strategy on the tuning period with the
  parameter moved one step down and one step up, using its declared step, or 10%
  of its range when there is no step, clamped to the range. The other parameters
  stay fixed. That gives up to 2 × (number of parameters) backtests, run in the
  process pool.
- G2 checks:
  - at least `g2_min_neighbours_profitable` (0.70) of the neighbours have a
    positive return;
  - the neighbours' median objective is at least `g2_min_neighbour_ratio` (0.5)
    times the chosen parameters' objective.
- Integer parameters move by at least 1. Boolean and choice parameters are left
  unchanged.

### 5. Monte Carlo drawdown

- Resample the version's trades (their net PnL as a fraction of equity at
  entry) with replacement, 1000 times, with a fixed seed.
- Compute the max drawdown of each resampled sequence. Report the median and the
  95th percentile.
- G2 check: the 95th percentile must be at most `g2_max_mc_drawdown` (0.35),
  which is my call, looser than the G1 backtest limit of 25%.

### 6. Gate G2 and the CLI

- G2 keeps its current checks: walk-forward ratio, holdout profit, fees doubled,
  two or more profitable symbols. It adds the checks from sections 1 and 3-5.
  Each is shown with its value and threshold, as now.
- `incubator robustness <name|id>` runs everything in sections 1 and 3-5 and
  prints the report without changing stage. Exit code 0 means all checks pass,
  2 means some fail. It is stored as runs or gate checks so the dashboard can
  show it.
- "Profitable on at least 2 symbols" now uses the configured symbols, which
  includes SOLUSDT once it is downloaded.

### 7. Dashboard

On the candidate page, a **Consistency** section, built following the dataviz
skill's rules:

- quarterly returns as bars around a zero line (blue for profit, red for loss),
  with holdout quarters marked;
- a market-type table: days, return, pass or fail;
- deflated Sharpe, neighbour results, and the Monte Carlo drawdown distribution
  (median and 95th percentile).

New API fields or endpoints as needed. Tests cover them.

### 8. Short-term strategies (`incubator/strategies/`)

These rules are common to both:

- **Bars and filter.** 15m bars. A higher-timeframe trend filter approximated on
  15m bars, for example a slow EMA spanning several hours (a parameter).
- **Stop and size.** Every entry carries a stop-loss, ATR-based or structural.
  Size is a share of equity (the `allocation` parameter, as in `ma_cross`).
- **Time stop.** Close any position open longer than `max_hold_hours` (default
  72, range 12-72).
  - The entry time must come from the account, not the strategy's memory,
    because the paper runner doesn't replay history on restart.
  - **`Position` gets an `entry_ts` field.** The backtest broker and the paper
    ledger fill it in: the time the current position was opened, or 0 when flat.
- **Direction.** Long and short (`allow_short`, default true).
- **Pure.** No I/O and no clock reads, only `bar.ts`.

`day_breakout`:

- **Range:** the high and low of a window at the start of each UTC day
  (parameters: window length in hours, default about 8, i.e. 00:00-08:00 UTC).
- **Entry:** after the window, a 15m close beyond the range by a buffer (ATR
  fraction), in the trend's direction only. At most one entry per direction per
  day.
- **Exit:**
  - stop at the opposite side of the range, or an ATR stop, whichever is
    tighter (a parameter decides);
  - a take-profit at an R multiple, or a trailing stop;
  - the time stop.

`trend_pullback`:

- **Trend:** a fast EMA above a slow EMA (both on 15m, long enough to represent
  the hourly trend) means up; below means down.
- **Entry:** in an uptrend, when price pulls back to or below the fast EMA, or
  RSI dips under a threshold, and the bar closes back up. The mirror rule
  applies to downtrends.
- **Exit:** a stop below the recent swing low or at ATR × k, an ATR trailing
  stop, and the time stop.

Both strategies get parameter ranges for sweeps and tests in the style of the
existing strategies. Those tests include a hand-checked scenario for the time
stop and the daily range.

The target, not a gate: about 0.5-3 trades a day per symbol, so a few weeks on
the demo produce dozens of trades.

### 9. Data

- Add SOLUSDT (1h and 15m since 2022-01-01) to `config/default.yaml`'s
  recommended set and download it.
- Gaps are handled as today.

### 10. Testing

- Unit tests:
  - quarter splitting, including partial quarters;
  - market-type labelling;
  - deflated Sharpe against a published example;
  - neighbour generation (steps, clamping, integers);
  - Monte Carlo with a fixed seed;
  - the objective's ordering on synthetic equity curves: steady beats spiky with
    the same total, and idle is not rewarded.
- Gate tests for the new G2 checks: pass and fail for each.
- Strategy tests: the causality check passes, the time stop fires at the limit,
  and every entry has a stop.
- Coverage of core, backtest and risk stays at 80% or more; the new evaluation
  code should be covered similarly.
- End-to-end (my call): this runs on the owner's real registry, which is what
  it is for (`retire` undoes a promotion). `ma_cross` #1 gets `robustness 1`,
  not `promote`: it is already in paper, and G3 is disabled.
- End-to-end: on the real data, run `sweep`, `walkforward`, `robustness` and
  `promote` for both new strategies, and report the results to the owner. A failing result is a valid outcome.

### 11. One strategy on several symbols in paper (owner's decision)

The owner chose this so that a passing strategy trades every symbol it passed
on, for faster results.

- **Deployments.** A paper *deployment* is a (version, symbol) pair, with its own
  integer id, virtual capital, ledger, run, orders and fills. Paper state is keyed
  by deployment instead of by version. The timeframe stays the version's.
- **Bybit rule kept.** One position per symbol on the account, so at most one
  active deployment per symbol. That covers all versions together.
- **Order link ids** use the deployment id, `i{deployment}-{bar_ts_sec}-{n}` and
  `k{deployment}-{ms}`. The same version on two symbols can then never produce
  the same link id.
- **Creating deployments.**
  - When a version is promoted to paper, a deployment is created for each
    symbol where its G2 scorecard passed and no other active deployment holds the
    symbol. Symbols that are already taken are skipped, and the promote output
    says so.
  - `incubator paper deploy <version> --symbol S` and
    `paper undeploy <deployment>` let the owner add or remove deployments by
    hand. They are refused while the runner is running.
  - Undeploying a deployment that holds a position is refused unless forced, as
    `paper reset` is today.
- **Existing versions.** `ma_cross` #1, already in paper, gets a BTCUSDT
  deployment.
- **Runner and kill.** `paper start` runs every active deployment of every paper
  version; `-v` still filters by version. The kill switch, reconciliation, risk
  limits and restart recovery work per deployment, exactly as they work per
  version today. Retirement on the drawdown limit retires the whole version and
  stops all its deployments.
- **Dashboard and CLI** show one card or row per deployment, with version and
  symbol.
- **Migration.** The paper tables in the owner's registry are empty, so the
  migration is to drop and recreate them. A registry that has paper state must be
  refused with a clear message, not silently converted.
- **Tests.** The existing paper, CLI, dashboard and crash-drill tests are adapted.
  The crash drill gains one version deployed on two symbols.

## Left to the builder

- The exact `consistency` formula, within the rules in section 2.
- Default parameter values and ranges for both strategies.
- How the scorecard is stored: extra metrics on runs, gate-check details, or a
  new table.
- The chart details on the dashboard, within the dataviz rules.
