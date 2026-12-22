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
# Download every dataset in config/default.yaml (BTCUSDT and ETHUSDT on 1h and 15m from 2022-01-01)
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
`evaluation.objective` (default Sharpe; sets with fewer than `min_trades`
trades are not ranked) is run on the following test window. The test
windows are stitched into one out-of-sample equity curve.

**Stages and gates.** `backtest → validation → paper → live`, plus `retired`.
Thresholds are in `config/default.yaml` under `gates:` and are starting
values to tune, not proven targets.

| Gate | Checks (all must pass) |
|---|---|
| G1 backtest → validation | on the tuning period: ≥ 100 trades, ≥ 2 years of data, return > 0, profit factor ≥ 1.2, max drawdown ≤ 25% |
| G2 validation → paper | walk-forward out-of-sample Sharpe ≥ 50% of in-sample; holdout return > 0; return > 0 with fees doubled; profitable on ≥ 2 symbols with the same parameters |
| G3 paper → live | owner decision; disabled in v1 |

G2 reuses the latest walk-forward of the strategy version on the same symbol
and timeframe, or runs one. Every gate check, every run it needed and every
stage change is stored, so `report` (and the dashboard) shows why a
candidate moved or did not.

The registry is SQLite at `data/registry.db` (WAL mode, so the CLI,
dashboard and paper runner can use it at the same time). Its tables:
strategies, versions, runs, trades, equity_points, sweeps, sweep_points,
walkforwards, gate_checks, stage_history, alerts.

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

Pages:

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
uv run incubator paper start              # every version in stage paper
uv run incubator paper start -v 1 -v 4    # only these versions
uv run incubator paper start --simulate   # dry run: live public prices, fills simulated locally, no keys
uv run incubator paper status             # runner heartbeat, ledgers, positions
uv run incubator paper stop               # graceful stop; positions keep their exchange-side stop-loss
uv run incubator kill                     # KILL SWITCH (see below)
```

Run the runner in its own terminal, or with Docker Compose (Milestone 6). The
dashboard's **Paper trading** page shows it live and has the kill button.

How it works:

- **One paper strategy per symbol.** Bybit keeps one position and one
  stop-loss per symbol, so two strategies on the same symbol could not be
  told apart. `paper start` refuses that. Run a second strategy on another
  symbol.
- Each strategy has **virtual capital** (`paper.capital_per_strategy`, 1000
  USDT by default) and its own ledger. The run appears in the registry with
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
| Alert "kill switch (...)" | someone pressed kill, or the account drawdown / API error limit fired | check the account is flat; `paper reset <id>` for each strategy to trade again |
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
  strategies/  one file per strategy
  backtest/    engine, SimBroker, cost config, look-ahead checker
  evaluation/  metrics, market splits, sweeps, walk-forward, gates, service
  registry/    SQLite schema and repository (versions, runs, sweeps, gates)
  dashboard/   FastAPI app (api.py, paper_routes.py) for the web UI
  paper/       runner, Bybit demo adapter, simulated exchange, ledger, order store
  risk/        risk manager and kill switch flags
  cli.py
tests/
web/           Next.js dashboard UI (static export served by `incubator dashboard`)
Dockerfile, compose.yaml   runner and dashboard services
config/default.yaml
```
