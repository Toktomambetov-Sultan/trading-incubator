# Consistency Testing, Short-Term Strategies and Multi-Symbol Paper Deployments: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the incubator reject seasonal-fit strategies (quarterly and market-type consistency, deflated Sharpe, parameter neighbours, Monte Carlo drawdown, all in gate G2 and in the search objective). Add two 15m short-term strategies with a 72-hour time stop, and let one paper version trade several symbols.

**Architecture:**
- **New evaluation modules.** `consistency.py`, `dsr.py` and `robustness.py` are pure functions over equity curves, trades and candles. `Evaluator.robustness()` runs them, stores a JSON report in a new registry table, and adds its checks to G2.
- **Objective as a run metric.** The `consistency` objective is a run metric computed in `compute_metrics`, so sweeps and walk-forward need no changes beyond config.
- **Paper deployments.** Paper state moves from "per version" to "per deployment" (version + symbol): a new table and renamed key columns. The empty paper tables in the owner's registry are dropped and recreated.

**Tech Stack:** Python 3.12, pandas, numpy, SQLAlchemy 2, Pydantic 2, Typer, FastAPI, Next.js 16 with lightweight-charts. `statistics.NormalDist` from the standard library is used for normal quantiles. No new dependencies.

**Spec:** `docs/superpowers/specs/2026-12-22-consistency-and-day-trader-design.md`

## Global Constraints

Toolchain:
- Run Python through uv: `export VIRTUAL_ENV= ; uv run ...`. An external VIRTUAL_ENV is set.
- Write files as UTF-8.

Quality bar:
- `uv run ruff check .`, `uv run ruff format --check .` and `uv run mypy incubator` stay clean.
- Coverage of `incubator.core`, `incubator.backtest` and `incubator.risk` stays at 80% or more.
- Never mark a task done with failing tests.

Architecture rules:
- Strategies stay pure: bars in, intents out. No I/O, no clock reads, only `bar.ts`.
- The causality (look-ahead) check passes for every strategy.
- Every position has a stop-loss; the risk manager enforces it.
- Do not add dependencies. Use numpy, pandas and the standard library.
- Never read or print API keys. Live trading stays disabled.

Thresholds (config `gates:` and `evaluation:` defaults):
- Quarterly consistency: profitable quarters ≥ 0.60; top quarter profit share ≤ 0.30; worst quarter ≥ -0.10.
- Market types: label by the trailing 30-day return, ±10%; each type must return ≥ -0.02; a type needs ≥ 30 days to be judged.
- Deflated Sharpe ≥ 0.90.
- Neighbours: ≥ 0.70 profitable; median objective ≥ 0.5 × the chosen parameters' objective.
- Monte Carlo: 1000 resamples, fixed seed; 95th percentile drawdown ≤ 0.35.
- Symbols: the scorecard must pass on at least `g2_min_symbols` (2) symbols, including the version's own symbol. Deflated Sharpe, neighbours and Monte Carlo run on the own symbol only.
- The default objective becomes `consistency`. The walk-forward OOS/IS ratio stays Sharpe-based.

Short-term strategies:
- 15m bars, symbols BTCUSDT, ETHUSDT and SOLUSDT, long and short.
- Time stop `max_hold_hours` default 72 (range 12–72).
- The entry time comes from `Position.entry_ts`, never from strategy memory.

Paper rules:
- At most one active deployment per symbol, across all versions.
- Order link ids are `i{deployment}-{bar_ts_sec}-{n}`; kill ids are `k{deployment}-{ms}`.
- Hitting the drawdown limit retires the whole version and stops all its deployments.

## Review Focus

These are the five cases most likely to bite a user that no task tests by default. Each now has a test in the task named.

1. **An idle strategy** (no trades for whole quarters, or ever) must not score well. All-zero quarters are not profitable, and the objective ranks idle below steady. Task 2: `test_idle_is_not_rewarded`.
2. **Zero or negative total profit** must fail the top-quarter-share check, with no division by zero and no accidental pass. Task 2: `test_top_share_fails_when_total_profit_not_positive`.
3. **A window too short for quarters, or for any bucket** (walk-forward test windows, a few days of data) must fall back to monthly buckets or be unranked, never crash. Task 2: `test_short_window_uses_months_and_tiny_window_is_unranked`.
4. **A time stop across a paper runner restart and a position flip.** `entry_ts` survives the ledger round trip and resets on a flip. Task 1: `test_ledger_entry_ts_survives_state_and_resets_on_flip`.
5. **An old-layout registry with paper state** must be refused with a clear message, never silently converted or dropped. Task 10: `test_old_layout_with_rows_is_refused`.

---

### Task 1: `Position.entry_ts` in backtest and paper

**Files:**
- Modify: `incubator/core/models.py` (`Position`), `incubator/backtest/broker.py` (`position`, fill handling), `incubator/paper/ledger.py` (`position`)
- Test: `tests/test_broker.py`, `tests/test_paper.py`

**Interfaces:**
- Produces: `Position.entry_ts: int = 0`. It is the time of the fill that opened the current position, or of the flip fill on a reversal, and 0 when flat. `Ledger.position.entry_ts` equals `Ledger.trade.entry_ts`, or 0 when there is no open trade.

- [ ] **Step 1: Write failing tests**

```python
# tests/test_broker.py
def test_entry_ts_set_on_open_kept_on_add_reset_on_flat_and_flip(): ...
    # open at bar 1 -> entry_ts == ts[1]; add at bar 3 -> still ts[1];
    # flip at bar 5 -> ts[5]; close at bar 7 -> 0

# tests/test_paper.py
def test_ledger_entry_ts_survives_state_and_resets_on_flip():
    led = Ledger(symbol="BTCUSDT", capital=1000, qty_step=0.001, bar_ms=H)
    led.apply_fill("buy", 0.1, 100, 0.0, T0, "signal")
    assert Ledger.from_state(led.to_state()).position.entry_ts == T0
    led.apply_fill("sell", 0.2, 101, 0.0, T0 + H, "signal")   # flip
    assert led.position.entry_ts == T0 + H
    led.apply_fill("buy", 0.1, 100, 0.0, T0 + 2 * H, "signal")
    assert led.position.entry_ts == 0
```

Write the broker test body using the existing broker test helpers in `tests/test_broker.py`.

- [ ] **Step 2: Run them and see them fail.** Run `uv run pytest tests/test_broker.py tests/test_paper.py -k entry_ts -q`. Expected: FAIL, because `Position` has no `entry_ts`.
- [ ] **Step 3: Implement.**
  - Add the field to `Position`.
  - In the broker, track `self._entry_ts`: set it when a fill moves the position from flat or flips its sign, clear it when flat.
  - In the ledger, take it from `self.trade.entry_ts`.
- [ ] **Step 4: Run the full suite.** Run `uv run pytest -q -p no:warnings`. Expected: all pass, including the causality tests.
- [ ] **Step 5: Commit** with message `feat: Position.entry_ts in backtest broker and paper ledger`.

---

### Task 2: Period buckets and the `consistency` metric and objective

**Files:**
- Create: `incubator/evaluation/consistency.py`
- Modify: `incubator/evaluation/metrics.py` (`compute_metrics` adds keys), `incubator/core/config.py` (`EvaluationConfig.objective`), `config/default.yaml`, `tests/test_cli.py` fixture if it pins the objective
- Test: `tests/test_consistency.py`

**Interfaces:**
- Produces, in `incubator/evaluation/consistency.py`:
  - `@dataclass(frozen=True) class Bucket: start_ts: int; end_ts: int; ret: float; pnl: float`
  - `period_buckets(ts: np.ndarray, equity: np.ndarray, initial: float, unit: Literal["quarter", "month", "auto"] = "auto") -> list[Bucket]`
    - `auto` means quarters when the span is at least 180 days, otherwise months.
    - Buckets are UTC calendar periods. A bucket covering less than half its period is dropped.
    - `ret` = end equity / start equity - 1, where start equity is the last equity before the bucket, or `initial`.
    - `pnl` = end equity - start equity.
  - `period_stats(buckets: list[Bucket]) -> dict[str, float | None]` returns:
    - `n_periods`
    - `profitable_periods`: share of buckets with `ret > 0`; idle buckets count as not profitable
    - `top_period_share`: max `pnl` / sum of `pnl`, or `None` when the sum is ≤ 0
    - `worst_period`
    - `median_period`
    - `consistency`
  - `consistency_score(rets: Sequence[float], top_share: float | None) -> float | None`. `None` when there are fewer than 2 buckets. Otherwise, with `m` the median return and `p` the profitable share:
    - when `m > 0` and `top_share` is not None: `m * p * min(1, 0.30 / top_share)`;
    - otherwise: `m - (1 - p)`, which is always below any positive score.
- `compute_metrics` merges `period_stats(period_buckets(ts, equity, initial_capital))` into its result.
- `EvaluationConfig.objective` adds `"consistency"` to its Literal; the default becomes `"consistency"`. `sweep.score` needs no change, because `consistency` is a normal metric key; `None` means unranked.

- [ ] **Step 1: Write failing tests** in `tests/test_consistency.py`. Use synthetic hourly equity over 2023-01-01 to 2024-12-31:

```python
def test_quarters_and_partial_quarter_dropped():   # start 2023-02-20: Q1 partial (<50%) dropped
    b = period_buckets(ts, eq, 1000.0, "quarter"); assert b[0].start_ts == Q2_2023 and len(b) == 7
def test_steady_beats_spiky_with_same_total():
    # steady: +2% every quarter; spiky: +17.2% in one quarter, 0 elsewhere (same final equity)
    assert period_stats(steady)["consistency"] > period_stats(spiky)["consistency"]
    assert period_stats(spiky)["top_period_share"] == pytest.approx(1.0)
def test_idle_is_not_rewarded():                    # flat equity
    s = period_stats(period_buckets(ts, flat, 1000.0))
    assert s["profitable_periods"] == 0 and s["consistency"] < period_stats(steady)["consistency"]
def test_top_share_fails_when_total_profit_not_positive():
    assert period_stats(losing)["top_period_share"] is None
def test_short_window_uses_months_and_tiny_window_is_unranked():
    assert len(period_buckets(ts_90_days, eq, 1000.0)) == 3        # auto -> months
    assert period_stats(period_buckets(ts_10_days, eq, 1000.0))["consistency"] is None
def test_compute_metrics_includes_consistency_keys(): ...           # keys present on a real backtest
def test_sweep_ranks_by_consistency():
    assert score({"trades": 50, "consistency": 0.01}, "consistency", 10) == 0.01
    assert score({"trades": 50, "consistency": None}, "consistency", 10) == -math.inf
```

- [ ] **Step 2: Run them and see them fail.** Run `uv run pytest tests/test_consistency.py -q`. Expected: FAIL on import.
- [ ] **Step 3: Implement** `consistency.py`. Bucket boundaries come from `pd.Timestamp(..., tz="UTC").to_period("Q" or "M")`. Wire it into `compute_metrics`, the config Literal and default, and a commented `objective: consistency` line in `config/default.yaml`.
- [ ] **Step 4: Run the full suite.** Run `uv run pytest -q -p no:warnings`. Expected: all pass. Tests that assert the default objective is `sharpe` must be updated to `consistency`.
- [ ] **Step 5: Commit** with message `feat: quarterly consistency metric and objective`.

---

### Task 3: Market-type labels and the per-symbol scorecard

**Files:**
- Modify: `incubator/evaluation/consistency.py`, `incubator/core/config.py` (`GatesConfig`)
- Test: `tests/test_consistency.py`

**Interfaces:**
- Consumes: `period_buckets`, `period_stats` from Task 2.
- Produces:
  - `label_market_types(candles: pd.DataFrame, window_days: int = 30, threshold: float = 0.10) -> pd.Series`. Indexed by UTC day, with values `"up" | "down" | "sideways"`. It uses the daily close and the trailing `window_days` return. Days before a full window are dropped.
  - `class MarketTypeResult(BaseModel): label: str; days: int; ret: float; judged: bool; passed: bool | None`
  - `class Scorecard(BaseModel)`, with fields:
    - `symbol: str`
    - `quarters: list[dict]`, holding `start_ts`, `ret`, `pnl` and `holdout: bool`
    - `stats: dict[str, float | None]`, from `period_stats` with unit quarter
    - `market_types: list[MarketTypeResult]`
    - `checks: list[GateCheck]`
    - `passed: bool`
  - `scorecard(symbol: str, ts: np.ndarray, equity: np.ndarray, initial: float, candles: pd.DataFrame, holdout_start_ts: int, cfg: GatesConfig) -> Scorecard`
    - The strategy's daily returns are compounded per label.
    - A type is judged only with `days >= cfg.g2_regime_min_days`.
    - The checks are named `profitable quarters`, `top quarter share`, `worst quarter` and `market type <label>`.
- New `GatesConfig` fields, with exact defaults:
  - `g2_min_profitable_quarters: float = 0.60`
  - `g2_max_quarter_profit_share: float = 0.30`
  - `g2_worst_quarter: float = -0.10`
  - `g2_min_regime_return: float = -0.02`
  - `g2_regime_window_days: int = 30`
  - `g2_regime_threshold: float = 0.10`
  - `g2_regime_min_days: int = 30`
- Add these as commented lines in `config/default.yaml`.

- [ ] **Step 1: Write failing tests**

```python
def test_market_type_labels():          # price +20% over 30 days -> "up"; -20% -> "down"; flat -> "sideways"
def test_scorecard_passes_steady_and_fails_spiky(): ...
def test_flat_through_downtrend_passes_market_type():   # strategy flat while the symbol falls -> ret 0 >= -0.02
def test_market_type_with_few_days_is_reported_not_judged():
    mt = next(m for m in card.market_types if m.label == "down"); assert mt.judged is False and mt.passed is None
def test_scorecard_marks_holdout_quarters(): ...
```

- [ ] **Step 2: Run them and see them fail.** Expected: FAIL on import.
- [ ] **Step 3: Implement.** The thresholds come only from `cfg`.
- [ ] **Step 4: Run.** Run `uv run pytest tests/test_consistency.py -q`. Expected: PASS.
- [ ] **Step 5: Commit** with message `feat: market-type labels and consistency scorecard`.

---

### Task 4: Deflated Sharpe ratio

**Files:**
- Create: `incubator/evaluation/dsr.py`
- Modify: `incubator/registry/repo.py` (trial lookup)
- Test: `tests/test_dsr.py`

**Interfaces:**
- Produces:
  - `deflated_sharpe(sr: float, n_obs: int, skew: float, kurtosis: float, n_trials: int, trials_sr_var: float) -> float`
    - All Sharpe values here are **per observation**, not annualized.
    - The expected maximum is `SR0 = sqrt(V) * ((1-γ)·Φ⁻¹(1-1/N) + γ·Φ⁻¹(1-1/(N·e)))`, with `γ = 0.5772156649`, and `SR0 = 0` when `N == 1`.
    - The result is `Φ((sr - SR0)·sqrt(n_obs-1) / sqrt(1 - skew·sr + (kurtosis-1)/4·sr²))`.
    - `kurtosis` is the non-excess (Pearson) value.
    - Use `statistics.NormalDist`.
  - `Registry.sweep_sharpes(strategy: str, symbol: str, timeframe: str) -> list[float]`. Returns the `metrics["sharpe"]` (annualized) of every non-error sweep point whose sweep matches. Points with no Sharpe are skipped.

- [ ] **Step 1: Write failing tests**

```python
def test_single_trial_is_probabilistic_sharpe():
    # N=1 -> SR0 = 0; compare with the PSR formula written out in the test
def test_more_trials_lower_dsr():
    assert deflated_sharpe(0.1, 1000, 0, 3, 100, 0.002) < deflated_sharpe(0.1, 1000, 0, 3, 10, 0.002)
def test_paper_example():
    # Bailey & Lopez de Prado (2014) numerical example: annualized SR 2.5 on 1250 daily
    # observations, skew -3, kurtosis 10, N=100 trials, variance of annualized trial SRs 0.5
    # -> DSR ~= 0.90. Convert to per-observation: sr = 2.5/sqrt(250), V = 0.5/250.
    assert deflated_sharpe(2.5 / 250**0.5, 1250, -3, 10, 100, 0.5 / 250) == pytest.approx(0.90, abs=0.01)
def test_sweep_sharpes_reads_matching_points(tmp_path): ...
```

If `test_paper_example` disagrees, fetch the paper (Bailey and López de Prado, "The Deflated Sharpe Ratio", 2014) and check the formula and the example's inputs before changing either the code or the test.

- [ ] **Step 2: Run them and see them fail.** Expected: FAIL on import.
- [ ] **Step 3: Implement both functions.**
- [ ] **Step 4: Run.** Run `uv run pytest tests/test_dsr.py -q`. Expected: PASS.
- [ ] **Step 5: Commit** with message `feat: deflated Sharpe ratio and sweep trial lookup`.

---

### Task 5: Neighbourhood check and Monte Carlo drawdown

**Files:**
- Create: `incubator/evaluation/robustness.py`
- Test: `tests/test_robustness.py`

**Interfaces:**
- Consumes: `param_space(cls) -> dict[str, Dim]`, `Dim(name, low, high, step, is_int)`, `Dim.snap`, `SweepRunner`, `Task` (all in `evaluation/sweep.py`).
- Produces:
  - `neighbours(params: Mapping[str, Any], space: Mapping[str, Dim]) -> list[dict[str, Any]]`. For each numeric dim, ±1 step, or ±10% of `high - low` when `step` is None. Values are clamped and snapped; integer dims move by at least 1. Variants equal to the original are dropped; bool and choice parameters are untouched.
  - `class NeighbourResult(BaseModel): params: dict; changed: str; total_return: float | None; objective: float | None`
  - `mc_drawdowns(trade_returns: Sequence[float], samples: int = 1000, seed: int = 0) -> tuple[float, float]`. Bootstraps the trade-return sequence with replacement, compounds it, and returns `(median, p95)` of the max drawdowns. With no trades it returns `(0.0, 0.0)`.
  - `trade_returns(trades: Sequence[Trade], equity_ts: Sequence[int], equity: Sequence[float], initial: float) -> list[float]`: `net_pnl / equity at the bar before entry_ts`.

- [ ] **Step 1: Write failing tests**

```python
def test_neighbours_step_clamp_int_and_bool():
    # int dim at its low bound -> only +1 variant; float dim without step -> ±10% of range; bool unchanged
def test_mc_drawdown_is_deterministic_and_ordered():
    a = mc_drawdowns([0.02, -0.01, 0.03, -0.02] * 20); assert a == mc_drawdowns([0.02, -0.01, 0.03, -0.02] * 20)
    assert 0 <= a[0] <= a[1] < 1
def test_mc_no_trades(): assert mc_drawdowns([]) == (0.0, 0.0)
```

- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement it** with numpy vectorized resampling (`rng.choice` with shape `(samples, n)`).
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** with message `feat: parameter neighbours and Monte Carlo drawdown`.

---

### Task 6: Robustness report, G2 integration, registry storage and CLI

**Files:**
- Modify:
  - `incubator/evaluation/robustness.py` (report)
  - `incubator/evaluation/service.py` (`Evaluator.robustness`, `evaluate_g2`)
  - `incubator/evaluation/gates.py` (`g2` accepts extra checks)
  - `incubator/core/config.py`
  - `config/default.yaml`
  - `incubator/registry/db.py` (`RobustnessRow`)
  - `incubator/registry/repo.py`
  - `incubator/cli.py` (`robustness` command)
- Test: `tests/test_evaluation.py`, `tests/test_cli.py`

**Interfaces:**
- Consumes: Tasks 2–5.
- Produces:
  - New `GatesConfig` fields:
    - `g2_min_deflated_sharpe: float = 0.90`
    - `g2_min_neighbours_profitable: float = 0.70`
    - `g2_min_neighbour_ratio: float = 0.5`
    - `g2_max_mc_drawdown: float = 0.35`
    - `g2_mc_samples: int = 1000`
  - `class RobustnessReport(BaseModel)`:
    - `version_id: int`
    - `created_ts: int`
    - `scorecards: dict[str, Scorecard]`
    - `deflated_sharpe: float | None`
    - `trials: int`
    - `neighbours: list[NeighbourResult]`
    - `mc_drawdown_median: float`
    - `mc_drawdown_p95: float`
    - `checks: list[GateCheck]`
    - `passed: bool`
    - `passing_symbols: list[str]`
  - `Evaluator.robustness(v: VersionInfo, on_progress: Progress | None = None) -> RobustnessReport`:
    - Backtest the full history (tuning plus holdout) on each G2 symbol, with purpose `full:{SYM}`, and build a scorecard per symbol.
    - Run deflated Sharpe on the own symbol, over the **tuning** backtest's per-bar returns, with trials from `sweep_sharpes` converted to per-bar scale.
    - Run neighbours on the own symbol's tuning market through `SweepRunner`.
    - Run Monte Carlo on the own symbol's tuning-backtest trades.
    - Checks:
      - `consistent symbols`: passing scorecards ≥ `g2_min_symbols`, and the own symbol among them
      - `deflated Sharpe`
      - `neighbours profitable`
      - `neighbour objective ratio`
      - `Monte Carlo drawdown p95`
    - Save the report with `Registry.save_robustness(report) -> None`; `Registry.latest_robustness(version_id) -> RobustnessReport | None`. The `robustness_reports` table has `id` PK, `version_id`, `created_ts` and `report` JSON.
  - `gates.g2(..., extra_checks: Sequence[GateCheck] = ())` appends the extra checks. `evaluate_g2` calls `robustness(v)` and passes `report.checks`.
  - CLI `incubator robustness <name|id> [--config]` prints each scorecard (quarters as a compact table, market types) and each check with ok/FAIL. It exits with 2 when the report fails and never changes the stage.

- [ ] **Step 1: Write failing tests**
  - In `tests/test_evaluation.py`, using the existing synthetic-market fixtures:
    - `test_robustness_report_checks_and_storage`: the report has all five checks, is stored, and `latest_robustness` returns it.
    - `test_g2_includes_robustness_checks`: the check names appear in the `GateResult`.
    - `test_consistent_symbols_requires_own_symbol`: a fake where only the other two symbols pass → check fails.
  - In `tests/test_cli.py`:
    - `test_robustness_command_prints_and_does_not_promote`: exit code 0 or 2, the stage is unchanged, and the output contains "profitable quarters" and "deflated Sharpe".
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement it.** Register the table through `Base.metadata.create_all`; a new table needs no migration.
- [ ] **Step 4: Run the full suite.** Expected: all pass. The CLI test fixture may need `gates:` loosened so its synthetic data can still pass G2 where the existing test expects a pass. Keep the existing assertions.
- [ ] **Step 5: Commit** with message `feat: robustness report in G2 and incubator robustness command`.

---

### Task 7: Dashboard Consistency section

**Files:**
- Modify: `incubator/dashboard/api.py` (`/api/versions/{id}` adds `robustness`), `web/lib/api.ts` (types), `web/app/version/page.tsx`
- Create: `web/components/consistency.tsx`
- Test: `tests/test_dashboard_api.py`

**Interfaces:**
- Consumes: `Registry.latest_robustness`.
- Produces: `GET /api/versions/{id}` returns `"robustness": RobustnessReport | null`. The web component is `<ConsistencyPanel report={...} />`.

- [ ] **Step 1: Write a failing test.** `test_version_detail_includes_robustness`: save a report through the registry, GET it, assert `robustness.scorecards` has the symbol and `checks` is not empty.
- [ ] **Step 2: Run it and see it fail.**
- [ ] **Step 3: Implement the API field.** Then build the panel, following the dataviz skill (invoke it first):
  - one quarterly bar chart per symbol around a zero line, blue for gains and red for losses, with holdout quarters marked by a texture or outline plus a legend note;
  - a market-type table;
  - a checks table with value and threshold;
  - deflated Sharpe, neighbours and Monte Carlo as stat tiles.
  - Wrapping rows need a row gap.
- [ ] **Step 4: Verify.**
  - `uv run pytest tests/test_dashboard_api.py -q` passes.
  - `cd web && npx tsc --noEmit && npm run build` succeeds.
  - Headless Chrome screenshots of `/version/?id=<id>` at 1400 and 700 px, using `--virtual-time-budget=15000`, show no overlapping boxes.
- [ ] **Step 5: Commit** with message `feat: consistency panel on the candidate page`.

---

### Task 8: `day_breakout` strategy

**Files:**
- Create: `incubator/strategies/_common.py`, `incubator/strategies/day_breakout.py`
- Test: `tests/test_strategies_short.py`

**Interfaces:**
- Consumes: `Position.entry_ts` (Task 1), the `Strategy`/`Params`/`param` SDK, `ta.ema`, `ta.atr`.
- Produces:
  - `_common.time_stop_hit(bar_ts: int, bar_ms: int, entry_ts: int, max_hold_hours: float) -> bool`: `entry_ts > 0 and bar_ts + bar_ms - entry_ts >= max_hold_hours * 3_600_000`.
  - `_common.trail(stop: float | None, close: float, atr: float, k: float, long: bool) -> float | None`: only tightens; `k <= 0` returns `stop`.
  - `DayBreakout` with `name = "day_breakout"`, `version = "1"`, `timeframe = "15m"`, `symbols = ("BTCUSDT", "ETHUSDT", "SOLUSDT")`. Parameters:

    | Parameter | Default | Low | High | Step |
    |---|---|---|---|---|
    | `range_hours` | 8 | 2 | 12 | 1 |
    | `buffer_atr` | 0.1 | 0 | 1 | 0.05 |
    | `atr_period` | 14 | 5 | 50 | 1 |
    | `stop_atr` | 2.0 | 0.5 | 5 | 0.25 |
    | `target_r` (0 = none) | 2.0 | 0 | 5 | 0.5 |
    | `trail_atr` (0 = none) | 0 | 0 | 5 | 0.5 |
    | `trend_ema` | 200 | 50 | 800 | 50 |
    | `max_hold_hours` | 72 | 12 | 72 | 12 |
    | `allocation` | 0.5 | 0.05 | 1.0 | — |

    `allow_short: bool = True`.
  - Indicators (vectorized and causal):
    - `range_high` and `range_low`: the day's window high and low, defined only on bars at or after the window's end, within the same UTC day;
    - `first_up` and `first_down`: true on the day's first bar whose close is beyond range ± `buffer_atr·ATR`;
    - `ema`, `atr`.
  - Entry is long on `first_up` with `close > ema`, short on `first_down` with `close < ema`. This keeps "one entry per direction per day" stateless, so it is restart-safe.
  - The stop is the tighter of the opposite range side and `close ∓ stop_atr·ATR`.
  - Exit: the target is `entry ± target_r·R` as `take_profit`; an optional trailing stop goes through a `StopsIntent`; and `time_stop_hit` flattens with tag `"time stop"`.

- [ ] **Step 1: Write failing tests**

```python
def test_day_breakout_passes_lookahead_check(): ...            # existing look-ahead checker on 15m random walk
def test_range_and_first_break_hand_checked():                  # hand-built day: window 00:00-02:00, break at 03:15
def test_every_entry_has_stop(): ...                            # all OrderIntents opening a position carry stop_loss
def test_time_stop_fires_at_limit():                            # entry at t; at t+72h-15m bar -> exit intent tagged "time stop"
def test_no_trade_against_trend(): ...
```

- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement it.**
- [ ] **Step 4: Run.** Run `uv run pytest tests/test_strategies_short.py -q` and `uv run incubator strategies`. Expected: PASS, and `day_breakout` is listed.
- [ ] **Step 5: Commit** with message `feat: day_breakout short-term strategy`.

---

### Task 9: `trend_pullback` strategy

**Files:**
- Create: `incubator/strategies/trend_pullback.py`
- Test: `tests/test_strategies_short.py`

**Interfaces:**
- Consumes: `_common.time_stop_hit` and `_common.trail` (Task 8).
- Produces: `TrendPullback` with `name = "trend_pullback"`, `version = "1"`, `timeframe = "15m"`, `symbols = ("BTCUSDT", "ETHUSDT", "SOLUSDT")`. Parameters:

  | Parameter | Default | Low | High | Step |
  |---|---|---|---|---|
  | `fast_ema` | 50 | 10 | 200 | 10 |
  | `slow_ema` | 200 | 50 | 800 | 50 |
  | `rsi_period` | 14 | 5 | 30 | 1 |
  | `rsi_entry` | 40 | 20 | 50 | 5 |
  | `swing_bars` | 8 | 3 | 30 | 1 |
  | `atr_period` | 14 | 5 | 50 | 1 |
  | `stop_atr` | 2.0 | 0.5 | 5 | 0.25 |
  | `trail_atr` | 2.5 | 0 | 6 | 0.5 |
  | `max_hold_hours` | 72 | 12 | 72 | 12 |
  | `allocation` | 0.5 | 0.05 | 1.0 | — |

  `allow_short: bool = True`.
  - Uptrend means `fast > slow`.
  - Long entry: the previous bar is a pullback (`close[1] <= fast[1]` or `rsi[1] < rsi_entry`), and the current close is above the fast EMA and above the previous close. The short entry mirrors this, with `rsi[1] > 100 - rsi_entry`.
  - The stop is the lower of the swing low over `swing_bars` and `close - stop_atr·ATR`, mirrored for shorts.
  - There is a trailing stop, and the time stop.

- [ ] **Step 1: Write failing tests.** In `tests/test_strategies_short.py`, write the same five kinds of test as Task 8 for `trend_pullback`: look-ahead, a hand-checked entry, a stop on every entry, the time stop at the limit, and the trailing stop only tightening.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement it.**
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** with message `feat: trend_pullback short-term strategy`.

---

### Task 10: Paper deployments: schema, migration and store

**Files:**
- Modify: `incubator/registry/db.py`, `incubator/registry/repo.py` (migration on open), `incubator/paper/store.py`
- Test: `tests/test_deployments.py`

**Interfaces:**
- Produces:
  - `PaperDeploymentRow`: `id` (int PK, autoincrement), `version_id` (FK versions), `symbol`, `active: bool`, `reason: str`, `created_ts`.
  - `PaperStrategyRow`: primary key becomes `deployment_id` (FK paper_deployments.id). It keeps a `version_id` column; the other columns are unchanged.
  - `PaperOrderRow.version_id` and `PaperFillRow.version_id` are renamed to `deployment_id`. Foreign fills keep `-1`.
  - Migration in `make_engine`, before `create_all`. If `paper_strategies` exists without a `deployment_id` column:
    - if `paper_strategies`, `paper_orders` and `paper_fills` are all empty, drop them, let `create_all` recreate them, and then create a deployment on the version's own symbol for every version in stage `paper`;
    - otherwise raise `RegistrySchemaError` (new, in `repo.py`) with this message: `"data/registry.db has paper-trading state in the old one-row-per-version layout; finish it with the previous release (incubator kill, then paper reset for each version) before upgrading"`. Use the actual path in the message.
  - `PaperStore`:
    - `create_deployment(version_id: int, symbol: str) -> DeploymentInfo` raises `ValueError` if another active deployment holds the symbol;
    - `list_deployments(active_only: bool = True) -> list[DeploymentInfo]`;
    - `get_deployment(id: int) -> DeploymentInfo | None`;
    - `deactivate_deployment(id: int, reason: str) -> None`;
    - `class DeploymentInfo(BaseModel): id: int; version_id: int; symbol: str; active: bool; reason: str; created_ts: int`.
  - Every existing `PaperStore` method's `version_id` argument and field becomes `deployment_id`: `load_strategy`, `save_strategy`, `delete_strategy`, `orders`, `fills`, `PaperOrder`, `PaperStrategyState`. `PaperStrategyState` also gets `version_id: int`.

- [ ] **Step 1: Write failing tests**

```python
def test_old_layout_empty_is_migrated_and_paper_versions_get_deployments(tmp_path):
    # build a db with the old paper_strategies schema (raw SQL) + a version in stage paper
    # open Registry -> deployment exists for that version on its symbol; new columns present
def test_old_layout_with_rows_is_refused(tmp_path):
    with pytest.raises(RegistrySchemaError, match="old one-row-per-version"): Registry(path)
def test_one_active_deployment_per_symbol(tmp_path): ...
def test_same_version_two_symbols_two_deployments(tmp_path): ...
```

- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement the schema, the migration and the store.** The runner and CLI won't compile against the store yet; continue straight into Task 11 before running the full suite.
- [ ] **Step 4: Run.** Run `uv run pytest tests/test_deployments.py -q`. Expected: PASS.
- [ ] **Step 5: Commit** together with Task 11. The suite is red between them.

---

### Task 11: Runner, kill, CLI and dashboard per deployment

**Files:**
- Modify:
  - `incubator/paper/runner.py` (`Slot`, link and kill prefixes, `start`, retire, `offline_kill`)
  - `incubator/cli.py` (`paper status/reset/deploy/undeploy`, promote output)
  - `incubator/evaluation/service.py` (`promote` creates deployments)
  - `incubator/dashboard/paper_routes.py`
  - `web/app/paper/page.tsx`
  - `tests/test_paper.py`
  - `tests/test_cli_paper.py`
  - `tests/test_dashboard_paper.py`
  - `tests/crash_drill.py`
  - `tests/test_crash_recovery.py`
- Test: the files above.

**Interfaces:**
- Consumes: Task 10's store API, and `RobustnessReport.passing_symbols` (Task 6).
- Produces:
  - `Slot` gains `deployment: DeploymentInfo`. `Slot.did` replaces `Slot.vid` for every key: state, orders, fills, link ids and the slots dict. `Slot.symbol` comes from the deployment.
  - `link_prefix(deployment_id)` and `kill_prefix(deployment_id)`.
  - `PaperRunner(..., version_ids=None)` loads the active deployments of paper versions, filtered by version when `version_ids` is given.
  - A drawdown retire on one slot flattens and stops every slot of the same version, deactivates its deployments, and retires the version.
  - `PromoteOutcome` gains `deployed: list[str]` and `skipped: dict[str, str]` (symbol → reason).
  - When promotion reaches `paper`, it creates a deployment for each symbol in `report.passing_symbols` that has no active deployment.
  - CLI:
    - `paper deploy <version> --symbol S` and `paper undeploy <deployment> [--force]` are both refused while the runner is running; undeploy also refuses when the ledger holds a position, unless forced.
    - `paper reset <deployment>`.
    - `paper status` prints one row per deployment, `#<deployment> <strategy> v<version> (#<version id>) <symbol>`.
  - Dashboard: `paper_status` entries gain `deployment_id`. The web card title shows `deployment #N · version #V`.

- [ ] **Step 1: Adapt the tests and add new ones.**
  - Existing tests: the `paper_version()` helper also creates a deployment and returns both.
  - New tests:
    - `test_one_version_on_two_symbols_runs_two_slots_with_distinct_link_ids`
    - `test_retire_stops_all_deployments_of_the_version`
    - `test_promote_to_paper_deploys_passing_free_symbols_and_skips_taken`, with a fake robustness report
    - `test_deploy_undeploy_cli`
  - The crash drill deploys **one version on BTCUSDT and ETHUSDT**, instead of two versions.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement it.**
- [ ] **Step 4: Run everything.**
  - `uv run pytest -q -p no:warnings`: all pass, including the crash drill.
  - ruff and mypy are clean.
  - `cd web && npx tsc --noEmit && npm run build`.
- [ ] **Step 5: Commit** Tasks 10 and 11 with message `feat: paper deployments (one version on several symbols)`.

---

### Task 12: SOLUSDT data, end-to-end run on real data, README

**Files:**
- Modify: `config/default.yaml` (`data.symbols` adds `SOLUSDT`), `README.md`

The README gets:
- the consistency gate and the `robustness` command;
- the `consistency` objective;
- the short-term strategies;
- deployments and `paper deploy`/`undeploy`;
- the updated layout listing.

- [ ] **Step 1: Download the new data.** Run `uv run incubator data fetch --symbol SOLUSDT --tf 1h --tf 15m --since 2022-01-01`, then `uv run incubator data status`. Expected: SOLUSDT 1h and 15m are stored with no unexplained gaps.
- [ ] **Step 2: Back up the registry.** Copy it to `data/registry.backup-2026-12-22.db`, then open it once (`uv run incubator report`) so the migration runs. Expected: `ma_cross` #1 has a BTCUSDT deployment (`uv run incubator paper status`).
- [ ] **Step 3: Score the existing paper version.** Run `uv run incubator robustness 1`. Record the result; failing is a valid outcome.
- [ ] **Step 4: Evaluate each new strategy.** For each of `day_breakout` and `trend_pullback`, on `--symbol BTCUSDT --tf 15m`:
  - run `sweep` (random, about 120 samples, objective consistency);
  - run `walkforward`;
  - run `promote` with the best parameters until it passes or fails, using the same commands as the README's evaluation section.
  Record every gate check.
- [ ] **Step 5: Run the full checks.** Run the full test suite, the coverage gate (`--cov-fail-under=80` on core, backtest and risk), ruff, mypy and the web build. Expected: all pass.
- [ ] **Step 6: Commit** the README and config with message `docs: consistency gate, short-term strategies, deployments; add SOLUSDT`.
- [ ] **Step 7: Report to the owner.**
  - Each strategy's G1 and G2 results, including the scorecard numbers.
  - What `ma_cross` #1 scores now.
  - Which deployments exist.
  - Any threshold that looks miscalibrated, with the evidence. Recommend, don't change.
