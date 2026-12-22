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
| 2. Strategy SDK and backtester | next |
| 3. Evaluation and registry | |
| 4. Dashboard | |
| 5. Paper trading on Bybit demo | |
| 6. Hardening | |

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

## Development

```sh
uv run pytest                     # tests
uv run ruff check . && uv run ruff format --check .
uv run mypy incubator             # core/ is checked with --strict
```

## Layout

```
incubator/
  core/        models, timeframes, config, logging
  data/        Bybit public client, downloader, Parquet store, gap checks
  sdk/ strategies/ backtest/ evaluation/ paper/ risk/ registry/ dashboard/   (later milestones)
  cli.py
tests/
config/default.yaml
```
