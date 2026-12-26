# Trading algorithm incubator

A single Python system where crypto trading strategies are written once,
backtested on Bybit history, validated out-of-sample, then paper-traded on the
Bybit demo account. The full design is in
[docs/Trading algorithm incubator — technical spec.docx](docs/).

Live trading is disabled in v1. The app refuses to load with
`INCUBATOR_ENV=live` or `allow_live: true`, and it never reads live API keys.

## Status

| Milestone | State |
|---|---|
| 1. Foundation and data | done |
| 2. Strategy SDK and backtester | done |
| 3. Evaluation and registry | done |
| 4. Dashboard | done |
| 5. Paper trading on Bybit demo | done (48-hour demo soak pending a Read-Write demo key) |
| 6. Hardening | done |
| Consistency gate, short-term strategies, paper deployments | done (see below) |

## Setup

Requires [uv](https://docs.astral.sh/uv/). uv installs Python 3.12 itself.

```sh
uv sync
cp .env.example .env    # only needed from Milestone 5 (demo keys)
```

## Market data

Candles come from Bybit's public V5 API (`/v5/market/kline`). No API key is
needed, and the client used for this cannot place orders.

```sh
# Download every dataset in config/default.yaml (BTCUSDT, ETHUSDT and SOLUSDT on 1h and 15m from 2022-01-01)
uv run incubator data fetch

# Or choose symbols, timeframes and start date (options can be repeated)
uv run incubator data fetch --symbol BTCUSDT --tf 1h --since 2022-01-01
uv run incubator data fetch -s SOLUSDT -s XRPUSDT -t 4h -t 1d

# Show coverage and gaps of everything stored
uv run incubator data status
```

How fetching works:

- **Incremental.** Only candles newer than the last stored one are requested.
  If `--since` is earlier than the first stored candle, the missing older range
  is backfilled.
- **Closed candles only.** The candle that is still forming is never stored.
- **Gaps** are found and reported after every fetch. `--repair-gaps` requests
  them again.
- **Funding rates** (perpetuals) and **instrument rules** (tick size, quantity
  step, minimum notional) are fetched for each symbol. Turn them off with
  `--no-funding` or in the config.
- **Rate limits.** Requests are spaced by `bybit.request_interval`. An HTTP 403
  from Bybit means an IP ban of at least 10 minutes. The fetch then stops and
  does not retry.

Timeframes supported: `1m 3m 5m 15m 30m 1h 2h 4h 6h 12h 1d`.

Where files are stored (under `data/`, which git ignores):

```
data/candles/<category>/<symbol>/<tf>.parquet   ts (UTC ms, candle open), open, high, low, close, volume, turnover
data/funding/<category>/<symbol>.parquet        ts, rate
data/market.db                                  SQLite: dataset coverage, instrument rules
```

To use other settings, copy `config/default.yaml` and pass `--config path.yaml`.

Logs are JSON lines in `logs/<process>.log`, rotated daily. Any field whose
name looks like a key, secret or token is masked.

## Backtesting

```sh
uv run incubator strategies                       # list strategies and their parameters
uv run incubator backtest ma_cross --symbol BTCUSDT --tf 1h
uv run incubator backtest rsi_reversion -s ETHUSDT -t 15m -p period=7 -p oversold=20
uv run incubator backtest donchian_breakout --since 2024-01-01 --fee-mult 2 --show-trades 10
uv run incubator backtest ma_cross --out results/ma.json   # full result: trades, fills, equity
```

Options: `--capital` (default 10,000 USDT), `--leverage` (default 1),
`--fee-mult`, `--slippage-ticks` (default 1), `--no-funding`, `--since` and `--until`.
Fetch the candles first with `incubator data fetch`.

Shipped example strategies: `ma_cross` (SMA crossover), `rsi_reversion`
(RSI mean reversion with limit entries), `donchian_breakout` (channel breakout
with a trailing stop). They are examples, not edges. With default parameters
all three lose money on 2022–2026 BTCUSDT 1h, mostly to fees.

Short-term strategies (15m bars, every trade closed within `max_hold_hours`,
72 h at most, by a time stop):

- `day_breakout`: each UTC day, the high and low of the first `range_hours`
  form a range; the day's first close beyond it (plus `buffer_atr` ATRs) opens
  a trade that way if it agrees with the `trend_ema`. Stop: the tighter of the
  other side of the range and `stop_atr` ATRs. Take-profit at `target_r` times
  the risk, optional ATR trailing stop.
- `trend_pullback`: in a trend (fast EMA above or below the slow EMA), wait for
  a pullback bar (close back to the fast EMA, or RSI past `rsi_entry`), then
  enter when price closes back with the trend. Stop: the wider of the swing
  extreme over `swing_bars` and `stop_atr` ATRs, then an ATR trailing stop.

```sh
uv run incubator sweep day_breakout -s BTCUSDT -t 15m --samples 120
uv run incubator walkforward trend_pullback -s BTCUSDT -t 15m
```

On BTCUSDT 15m 2022–2025 (tuning period), no parameter set of either one is
profitable after costs (best of 120: −26% and −27%). Before costs the best
`trend_pullback` set makes +114%: at this trade frequency taker fees and
slippage are the main obstacle, not the signal.

Every backtest is stored in the registry (`--no-save` to skip it).

### How fills are simulated

- **Timing.** On bar *t* the strategy sees only closed bars up to *t*. Its
  orders act from bar *t+1*: market orders fill at the next open.
- **Costs.**
  - Taker fee 0.055% and maker fee 0.02%, Bybit's standard rates.
  - Slippage of 1 tick on every taker fill.
  - Funding at each stored funding time: longs pay a positive rate,
    `qty × open × rate`.
- **Intrabar path.** Inside a bar, price is assumed to move
  open → low → high → close on an up bar and open → high → low → close on a
  down bar.
  - Limit orders, stop-loss, take-profit and liquidation trigger in the order
    price reaches them on that path. At the same price the order is
    liquidation, then stop-loss, then take-profit, then limit orders.
  - A price gap past a stop fills at the open.
- **Order types.**
  - Limit orders rest on the book and fill at their price as maker. A limit
    order that is already marketable when it arrives fills as taker at the
    open.
  - Stop-loss and take-profit fill as taker market orders.
- **Instrument rules.**
  - Quantities are rounded down to the qty step and prices to the tick size.
  - Orders below the minimum quantity or notional are rejected, and so are
    orders that would need more margin than equity covers at the chosen
    leverage.
- **End of run.** A position still open at the end is closed at the last close.

### Look-ahead protection

- **Every run.** Each backtest recomputes the strategy's indicators on
  truncated data and stops with `LookAheadError` if any value changes. That
  happens if, for example, an indicator uses `shift(-1)`.
- **Truncation test.** The test suite also runs every shipped strategy on
  full and truncated data and requires identical decisions. A strategy that
  peeks at future bars by any route fails that test
  ([tests/test_lookahead.py](tests/test_lookahead.py)).
- **Hand-checked scenario.**
  [tests/test_backtest_scenario.py](tests/test_backtest_scenario.py) checks
  the engine against a hand-calculated 3-trade scenario to the cent.

## Evaluation, registry and promotion

```sh
# Try many parameter sets in parallel (random search by default), best first
uv run incubator sweep ma_cross -s BTCUSDT -t 1h --samples 200
uv run incubator sweep ma_cross --method grid --points 4 -r fast=10:60 -r slow=100:400 -p allow_short=false

# Walk-forward: tune on each train window, score on the next unseen window
uv run incubator walkforward ma_cross -s BTCUSDT -t 1h

# Move a candidate one stage forward if its gate passes (prints every check)
uv run incubator promote ma_cross -p fast=40 -p slow=380 -p stop_atr=4.5
uv run incubator promote 3            # by version id

# Consistency and robustness report of a candidate (quarters, market types,
# deflated Sharpe, neighbours, Monte Carlo); it never changes the stage
uv run incubator robustness 3

uv run incubator report               # leaderboard of all candidates
uv run incubator report 3             # stage history, gate checks and runs of #3
uv run incubator retire 3 --reason "drawdown too deep"
```

**Candidates.** A candidate is a strategy version with one parameter set:
name + version + SHA of the source file + hash of the parameters. Editing the
strategy file changes the hash, so results always map to the exact code that
produced them. Promoting a candidate whose code changed since it was
registered is refused.

**Holdout.** The most recent 20% of each dataset (`evaluation.holdout_fraction`)
is never used for sweeps, walk-forward or G1. Gate G2 uses it exactly once.

**Walk-forward.** The tuning period is split into rolling windows (5 folds,
train 3x the test length by default). On each fold, `wf_samples` random
parameter sets are backtested on the train window, and the best one by
`evaluation.objective` (sets with fewer than `min_trades` trades are not
ranked) is run on the following test window. The test windows are stitched
into one out-of-sample equity curve.

**Objective.** Sweeps and walk-forward rank parameter sets by
`evaluation.objective`. The default, `consistency`, rewards results that are
spread over time rather than earned in one season: with the median quarterly
return m (monthly when the period is under 180 days), the share p of
profitable quarters and the largest quarter's share of the total profit, it is
`m · p · min(1, 0.30 / top share)` when m > 0 and the total is a profit, and
`min(m, 0) − (1 − p)` (always negative) otherwise.
`sharpe`, `sortino`, `calmar`, `return` and `profit_factor` are still
available.

**Stages and gates.** `backtest → validation → paper → live`, plus `retired`.
Thresholds are in `config/default.yaml` under `gates:` and are starting
values to tune, not proven targets.

| Gate | Checks (all must pass) |
|---|---|
| G1 backtest → validation | on the tuning period: ≥ 100 trades, ≥ 2 years of data, return > 0, profit factor ≥ 1.2, max drawdown ≤ 25% |
| G2 validation → paper | walk-forward out-of-sample Sharpe ≥ 50% of in-sample; holdout return > 0; return > 0 with fees doubled; profitable on ≥ 2 symbols with the same parameters; and the consistency and robustness checks below |
| G3 paper → live | owner decision; disabled in v1 |

**Consistency and robustness (part of G2).** A strategy should work in every
kind of market, not in one lucky season. G2 backtests the whole history on the
candidate's own symbol and on every symbol in `gates.g2_symbols` (default:
`data.symbols`) and scores each one:

| Check | Default |
|---|---|
| profitable quarters | ≥ 60% of UTC calendar quarters |
| top quarter share | no quarter brings more than 30% of the total profit |
| worst quarter | no quarter loses more than 10% |
| seasonality | profit added up per calendar month over all years (all Januaries, all Februaries, …): no calendar month brings more than 25% of the total profit (an even spread is about 8%), and at least half of the 12 months make money |
| market types | the return in up, down and sideways days (trailing 30-day return beyond ±10%) is ≥ −2% in each type with ≥ 30 days |
| consistent symbols | ≥ `g2_min_symbols` symbols pass all of the above, the own symbol included |
| deflated Sharpe | ≥ 0.90: the Sharpe ratio is still significant after counting every parameter set tried on this strategy, symbol and timeframe (Bailey & López de Prado) |
| neighbours | ≥ 70% of parameter sets one step away are profitable, and their median objective is ≥ 50% of the chosen set's |
| Monte Carlo drawdown | the 95th percentile drawdown over 1000 reshuffles of the trade order is ≤ 35% |

`incubator robustness <id>` prints the same report without promoting, and the
version page of the dashboard shows it as quarterly bars per symbol (hatched
bars are the holdout), 12 calendar-month seasonality bars, a market-type table
and the other checks.

G2 reuses the latest walk-forward of the strategy version on the same symbol
and timeframe, or runs one. Every gate check, every run it needed and every
stage change is stored, so `report` (and the dashboard) shows why a
candidate moved or did not.

The registry is SQLite at `data/registry.db` (WAL mode, so the CLI,
dashboard and paper runner can use it at the same time). Its tables:
strategies, versions, runs, trades, equity_points, sweeps, sweep_points,
walkforwards, gate_checks, stage_history, robustness_reports, alerts, and
the paper tables (paper_deployments, paper_strategies, paper_orders,
paper_fills, control).

**Upgrading an older registry.** Paper state from before deployments (one row
per version) is migrated automatically, in one transaction, the first time the
registry is opened: each (version, symbol) gets a deployment, active for
versions in stage paper, and the old state, orders and fills move under it. If
that state is still live (an open order or a ledger position), the registry
refuses to open: with the previous release run `incubator kill`, then
`incubator paper start` once and stop it, then upgrade. Back up with
`sqlite3 data/registry.db ".backup data/registry.backup.db"`, not a file
copy: the newest writes can sit in `registry.db-wal`.

## Dashboard

FastAPI serves the data, and a Next.js app (in `web/`) shows it. Both listen
on 127.0.0.1 only, and neither ever reads API keys.

```sh
# once, and after changing anything in web/ (needs Node.js 20+)
cd web && npm install && npm run build && cd ..

uv run incubator dashboard            # http://127.0.0.1:8000 (API docs: /api/docs)
```

`npm run build` writes a static site to `web/out`, which `incubator dashboard`
serves along with the API, so one process runs the whole dashboard. To work on
the UI with hot reload, run `uv run incubator dashboard` and `cd web && npm run dev`
side by side and open http://127.0.0.1:3000.

### Chart workspace (the home page)

The home page is a chart of one strategy's trades, with the statistics kept
to the sides:

- **Left**: every candidate grouped by stage (paper first), with a search box.
  Pick one to chart it.
- **Centre**: price chart of the run you pick (full history, G1, holdout,
  another symbol, or a paper run). Each trade is a shaded box from entry to
  exit (blue for a win, red for a loss) with entry arrows and exit labels
  (`SL`, `TP`, `exit`, `end` plus the P&L). The strategy's own indicators are
  drawn from its parameters: price-level lines (moving averages, ranges) on
  the price, the others (ATR, RSI) in a pane below. Volume and the run's
  equity curve can be switched on. An open paper position shows its entry,
  stop-loss and take-profit lines.
- **Timeframes**: 1m, 5m, 15m, 30m, 1h, 2h, 4h, 1D, 1W. Each is built from the
  coarsest stored timeframe that divides it (4h from 1h, 5m from 1m; weeks
  start on Monday, UTC), so nothing extra needs storing. A button is greyed out
  when no stored data is fine enough. For 1m and 5m, fetch them first:
  `uv run incubator data fetch --tf 1m --tf 5m`.
- **Chart types**: candles, hollow candles, Heikin-Ashi, OHLC bars, line, step
  line, area, baseline, and the time-free types Renko, range bars and N-line
  break. Renko and range bars take a box size (automatic: about one typical
  candle), and line break takes a number of lines. Time-free bars keep the time
  of the candle that made them, so trades and indicators still land in the
  right place.
- **Right**: the selected trade (entry, exit, holding time, exit reason, fees,
  funding), the trade list, the run's statistics, and a summary of the gates
  and the robustness report. **Full report** opens the whole candidate page in
  a window.

History loads as you scroll: the chart asks for 1,500 bars at a time
(`/api/chart/candles?symbol=&tf=&end=&limit=`). Clicking a trade on the chart
or in the list selects it and jumps to it, also after a timeframe change. The
address keeps the view (`?v=<candidate>&run=<run>&tf=4h&type=renko&t=<trade>`),
so a view can be bookmarked or shared. Backtest trades do not store their
stop-loss levels, so their boxes span entry to exit price.

On narrow windows the strategy list becomes a drawer (**☰ Strategies**), the
page menu folds into one button, and on phones the details move under the
chart. The kill switch stays in the top bar on every page.

Other pages (in the top menu):

- **Leaderboard**: every candidate by stage, with return, CAGR, drawdown,
  Sharpe, profit factor and trades.
- **Candidate**: parameters, stage history, every gate check with its value
  and threshold, all its runs, and its reference run.
- **Run**: metrics, candlestick chart with trade entries and exits,
  equity and drawdown (zoom is linked), and the trade list. Every stored run
  opens here.
- **Sweeps**: heatmap of any two parameters against any metric (the best value
  over the other parameters per cell), and the best parameter sets.
- **Walk-forward**: in- and out-of-sample Sharpe per fold, the parameters
  chosen per fold, and the stitched out-of-sample equity.
- **Paper trading**: runner heartbeat, each strategy's equity, position,
  stop-loss, orders, fills and last signals (pushed over a WebSocket every
  2 s), and the kill switch.
- **Data**: coverage and gaps of the stored candles. **Alerts**: runner events.

Charts use TradingView lightweight-charts. Colours follow a colour-blind-safe
palette: blue up and red down candles, never green against red. The pages
follow the system's light or dark mode.

## Paper trading (Bybit demo)

Strategies that passed both gates (stage `paper`) trade on the Bybit **demo**
account with real orders. v1 cannot trade live. It never reads a live key, and
the adapter checks at start-up that it talks to `api-demo.bybit.com`.

### Keys

Create the key on bybit.com **in Demo Trading mode** (switch to Demo Trading
first, then API → Create new key):

- *System-generated* key, **Read-Write**.
- Permissions: Contract → **Orders** and **Positions** only. No withdrawal and
  no transfer permissions.

Put it in `.env` (copied from `.env.example`, which must keep only placeholders):

```sh
BYBIT_DEMO_KEY=...
BYBIT_DEMO_SECRET=...
TELEGRAM_BOT_TOKEN=...   # optional alerts
TELEGRAM_CHAT_ID=...
```

At start-up the runner refuses to run if the key is read-only, can withdraw,
or the account it reaches is not the demo account.

### Running

```sh
uv run incubator paper start              # every active deployment of a version in stage paper
uv run incubator paper start -v 1 -v 4    # only the deployments of these versions
uv run incubator paper deploy 4 -s SOLUSDT   # trade version #4 on one more symbol
uv run incubator paper undeploy 7         # stop deployment #7 (refused while it holds a position, unless --force)
uv run incubator paper reset 7            # forget deployment #7's paper state; it starts fresh
uv run incubator paper start --simulate   # dry run: live public prices, fills simulated locally, no keys
uv run incubator paper status             # runner heartbeat, ledgers, positions
uv run incubator paper stop               # graceful stop; positions keep their exchange-side stop-loss
uv run incubator kill                     # KILL SWITCH (see below)
```

Run the runner in its own terminal, or with Docker Compose (Milestone 6). The
dashboard's **Paper trading** page shows it live and has the kill button.

How it works:

- **Deployments.** A deployment is one version trading one symbol. Promoting
  a version to paper deploys it on its own symbol and on every other symbol
  that passed its consistency checks, unless that symbol is taken. A symbol has
  at most one active deployment, because Bybit keeps one position and one
  stop-loss per symbol; `paper deploy` refuses a taken symbol. Deploy and
  undeploy while the runner is stopped.
- Each deployment has **virtual capital** (`paper.capital_per_strategy`, 1000
  USDT by default) and its own ledger. If one deployment of a version hits the
  drawdown limit, every deployment of that version is closed and the version
  is retired. The run appears in the registry with
  kind `paper`, so its equity, trades and metrics show up on the dashboard like
  a backtest.
- **Bars**: closed candles from Bybit's public kline WebSocket, with a REST
  fallback. The strategy code is the same as in the backtester.
- **Orders** are recorded *before* they are sent, with a deterministic
  `orderLinkId`. If a response is lost, the runner looks the order up instead
  of sending it again, so nothing is ever placed twice.
- **Fills** come from Bybit's execution list (de-duplicated by execution id).
  Exchange-side stop-loss and take-profit closes are credited to the strategy
  that owns the symbol.
- **Reconciliation** at start-up and every 3 minutes compares each ledger with
  the exchange position. A position without a stop-loss gets its stop back (or
  is closed). On a mismatch the strategy stops. If the mismatch is still there
  at the next check, the kill switch fires.
- **Restart recovery**: stop or crash the runner at any time. On the next start
  looks up every order whose outcome it did not see, catches up on missed
  fills, checks positions and stops, and resumes.

### Risk limits (`risk:` in config/default.yaml)

| Limit | Default | When hit |
|---|---|---|
| Stop-loss on every position | required | the order is rejected |
| Position size | 100% of the strategy's capital | the order is rejected |
| Leverage | 1x | the order is rejected |
| Orders per minute (per strategy) | 10 | the order is rejected |
| Daily loss | 5% | the strategy pauses until the next UTC day |
| Drawdown from peak | 20% | the position is closed and the version is retired |
| Account drawdown (all strategies) | 10% | the kill switch fires |
| Consecutive API errors | 5 | the kill switch fires |

### Kill switch

`uv run incubator kill` (or the dashboard button) cancels every incubator
order, closes every incubator position with a market order and stops the
runner. It prints how long that took. When the runner is running it does the
work within a second. When no runner is running, the CLI does it directly; the
dashboard button then answers that you must run `incubator kill` yourself.

A killed strategy stays stopped. To trade it again, check the account, then
`uv run incubator paper reset <version id>` (keeps the old run as history) and
`paper start`. If a kill is pending when `paper start` runs (say, the button was
pressed just after a crash), it carries out the kill instead of trading.
`paper reset-kill` clears a pending kill without doing anything.

### Alerts

Every event (start, stop, fills, risk breaches, mismatches, kills, a daily
summary) goes to the **Alerts** page and the log. If `TELEGRAM_BOT_TOKEN` and
`TELEGRAM_CHAT_ID` are set, it also goes to Telegram (`alerts:` in the config
switches fill messages and the daily summary off).

## Running with Docker

`compose.yaml` runs two services from one image: **runner** (`paper start`) and
**dashboard** (on http://127.0.0.1:8000, reachable from this machine only).
Only the runner gets `.env`; the dashboard never sees the keys.

```sh
docker compose up -d --build          # build and start both (also after code changes)
docker compose logs -f runner
docker compose run --rm runner incubator paper status
docker compose run --rm runner incubator kill     # kill switch (or the dashboard button)
docker compose stop runner            # graceful stop; positions keep their stop-loss
docker compose down                   # stop everything (data stays in the volume)
```

- Data lives in the named volume `incubator_data`, not in `./data`: SQLite's
  WAL mode is not safe on Docker Desktop bind mounts from Windows or macOS.
  Copy an existing local registry and candles into it once:

  ```sh
  docker compose run --rm --no-deps -v ./data:/seed:ro dashboard sh -c "cp -a /seed/. /app/data/"
  ```

  Research commands run the same way, for example
  `docker compose run --rm runner incubator promote ma_cross -p fast=40 ...`.
- `./config` is mounted read-only, so config changes need only
  `docker compose up -d` (the runner reads its config at start).
- Restart policy: the runner restarts after a crash (up to 5 times) and recovers
  its state. It stays down after `paper stop`, `docker compose stop` or a kill
  switch, because those exit cleanly.
- After rebuilding the image, use `docker compose up -d --build`.
  `docker restart` keeps the old image.

## Operations runbook

| You see | What it means | What to do |
|---|---|---|
| Dashboard: runner "not running" | the runner stopped or crashed | `docker compose logs runner`; `docker compose up -d` |
| Alert "ledger mismatch" | the exchange position differs from the ledger (manual trade on the demo account, missed fill) | look at the account on bybit.com; the strategy is stopped; if it does not clear at the next reconcile the kill switch fires |
| Alert "position had no stop-loss on the exchange; restored it" | someone removed the stop on bybit.com, or setting it failed | nothing; check why if it repeats |
| Alert "paused: daily loss ..." | daily loss limit hit | nothing; it resumes the next UTC day |
| Alert "retired: drawdown ..." | max drawdown hit | position closed, version retired; review it on the dashboard |
| Alert "kill switch (...)" | someone pressed kill, or the account drawdown / API error limit fired | check the account is flat; `paper reset <deployment>` for each deployment to trade again |
| Alert "strategy raised ...; stopped" | a bug in the strategy code | fix the code; changed code is a new version, which goes through the gates again |
| "a kill is pending" | kill requested while no runner was alive | `paper start` carries it out, or run `incubator kill` |
| Startup refused: read-only key / withdraw permission / environment | key problem | create a demo key as in [Keys](#keys) |

## Writing a strategy

Create `incubator/strategies/<name>.py` with one class. The engine finds it
automatically; nothing else changes.

```python
import math
import pandas as pd
from incubator.core.models import Bar, Intent
from incubator.sdk import indicators as ta
from incubator.sdk.context import Context
from incubator.sdk.strategy import Params, Strategy, param


class MyParams(Params):
    length: int = param(50, low=10, high=200, step=10)  # range used by sweeps


class MyStrategy(Strategy[MyParams]):
    name = "my_strategy"
    version = "1"
    params_model = MyParams
    symbols = ("BTCUSDT",)
    timeframe = "1h"

    @property
    def warmup_bars(self) -> int:
        return self.params.length + 1

    def indicators(self, data: pd.DataFrame):  # computed once, must be causal
        return {
            "sma": ta.sma(data["close"], self.params.length),
            "atr": ta.atr(data["high"], data["low"], data["close"], 14),
        }

    def on_bar(self, bar: Bar, ctx: Context) -> list[Intent]:
        sma, atr = ctx.ind("sma"), ctx.ind("atr")
        if math.isnan(sma):
            return []
        qty = ctx.qty_for_notional(ctx.equity * 0.95)
        if bar.close > sma and ctx.position.is_flat:
            return ctx.target_position(qty, stop_loss=bar.close - 3 * atr)
        if bar.close < sma and ctx.position.is_long:
            return ctx.target_position(0)
        return []
```

Rules:

- **No I/O.** A strategy gets bars and returns intents. It never touches the
  exchange, files or the clock.
- **Intents.** `OrderIntent` (market or limit, optional `stop_loss`,
  `take_profit` and `reduce_only`), `CancelIntent`, and `StopsIntent`, which
  moves the stops of the open position.
- **Context.**
  - `ctx` gives read-only history up to the current bar: `ctx.close`,
    `ctx.history(n)`, `ctx.ind(name, lag)`.
  - It also gives the account: `ctx.position`, `ctx.equity`, `ctx.cash`,
    `ctx.open_orders()`.
  - Helpers: `ctx.target_position()`, `ctx.qty_for_notional()`,
    `ctx.round_price()`.
- **Indicators** live in `incubator.sdk.indicators`: `sma`, `ema`, `rsi`,
  `atr`, `highest`, `lowest`. They are implemented here because pandas-ta
  pins numpy < 2.3 and cannot be installed with pandas 3.

## Development

```sh
uv run pytest                     # all tests (about a minute)
uv run ruff check . && uv run ruff format --check .
uv run mypy incubator             # core/ is checked with --strict
cd web && npm test && npx tsc --noEmit   # chart transforms (node's test runner)

# coverage of the core, backtest and risk code (must stay at 80% or more)
uv run pytest --cov=incubator.core --cov=incubator.backtest --cov=incubator.risk --cov-fail-under=80
```

`tests/test_crash_recovery.py` is the restart-recovery drill. A worker process
trades two strategies against a simulated exchange kept in a file, and the test
kills it at random moments, six times. Each time it restarts the runner and
checks that:

- no order is orphaned or stuck "submitting";
- every ledger equals its exchange position;
- every open position has a stop-loss;
- every execution is booked exactly once.

## Layout

```
incubator/
  core/        models, timeframes, config, logging
  data/        Bybit public client, downloader, Parquet store, gap checks
  sdk/         Strategy base class, Context, indicators, discovery
  strategies/  one file per strategy (_common.py: shared helpers, not a strategy)
  backtest/    engine, SimBroker, cost config, look-ahead checker
  evaluation/  metrics, market splits, sweeps, walk-forward, gates, service,
               consistency (quarters, market types), dsr (deflated Sharpe),
               robustness (neighbours, Monte Carlo, report)
  registry/    SQLite schema and repository (versions, runs, sweeps, gates)
  dashboard/   FastAPI app (api.py, chart.py, paper_routes.py) for the web UI
  paper/       runner, Bybit demo adapter, simulated exchange, ledger, store (deployments, orders, fills)
  risk/        risk manager and kill switch flags
  cli.py
tests/
web/           Next.js dashboard UI (static export served by `incubator dashboard`)
Dockerfile, compose.yaml   runner and dashboard services
config/default.yaml
```
