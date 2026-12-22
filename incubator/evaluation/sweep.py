"""Parameter sweeps: grid or random search over a strategy's parameter ranges,
run in parallel worker processes.

Each worker receives the market data once (pool initializer); a task is then
just (params, first bar, end bar), so walk-forward can reuse one pool for
every train and test window.
"""

from __future__ import annotations

import itertools
import math
import os
import random
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from typing import Any

import numpy as np

from incubator.backtest.config import BacktestConfig
from incubator.backtest.engine import run_backtest
from incubator.core.models import RunResult
from incubator.evaluation.market import Market
from incubator.registry.repo import SweepPoint
from incubator.sdk.strategy import AnyStrategy

StrategyClass = type[AnyStrategy]

# Metrics where lower is better; everything else is maximised.
LOWER_IS_BETTER = {"max_drawdown"}
OBJECTIVES = ("sharpe", "sortino", "calmar", "total_return", "cagr", "profit_factor")


@dataclass(frozen=True)
class Dim:
    name: str
    low: float
    high: float
    step: float | None
    is_int: bool

    def snap(self, x: float) -> float | int:
        if self.step:
            x = self.low + round((x - self.low) / self.step) * self.step
        x = min(max(x, self.low), self.high)
        if self.is_int:
            return round(x)
        return round(float(x), 10 if self.step else 4)

    def points(self, n: int) -> list[float | int]:
        if n <= 1 or self.low == self.high:
            return [self.snap((self.low + self.high) / 2)]
        vals = [self.snap(v) for v in np.linspace(self.low, self.high, n)]
        return list(dict.fromkeys(vals))  # dedupe, keep order

    def sample(self, rng: random.Random) -> float | int:
        return self.snap(rng.uniform(self.low, self.high))


def param_space(cls: StrategyClass) -> dict[str, Dim]:
    """The sweepable parameters of a strategy (those declared with param())."""
    dims: dict[str, Dim] = {}
    for name, field in cls.params_model.model_fields.items():
        extra = field.json_schema_extra if isinstance(field.json_schema_extra, dict) else {}
        raw = extra.get("sweep")
        if not isinstance(raw, dict):
            continue
        sweep: dict[str, Any] = dict(raw)
        dims[name] = Dim(
            name,
            float(sweep["low"]),
            float(sweep["high"]),
            float(sweep["step"]) if sweep.get("step") is not None else None,
            field.annotation is int,
        )
    return dims


def parse_range(spec: str, dims: Mapping[str, Dim]) -> Dim:
    """'fast=10:60' or 'fast=10:60:5' -> a Dim limited to that range."""
    if "=" not in spec:
        raise ValueError(f"expected name=low:high[:step], got {spec!r}")
    name, rng = spec.split("=", 1)
    name = name.strip()
    if name not in dims:
        raise ValueError(f"{name!r} is not a sweepable parameter ({', '.join(dims)})")
    parts = [float(x) for x in rng.split(":")]
    if len(parts) not in (2, 3) or parts[0] > parts[1]:
        raise ValueError(f"bad range {spec!r}: expected low:high[:step] with low <= high")
    base = dims[name]
    if parts[0] < base.low or parts[1] > base.high:
        raise ValueError(f"{name} range must stay within {base.low:g}..{base.high:g}")
    return Dim(name, parts[0], parts[1], parts[2] if len(parts) == 3 else base.step, base.is_int)


def grid(
    dims: Sequence[Dim], points: int, fixed: Mapping[str, Any] | None = None
) -> list[dict[str, Any]]:
    axes = [d.points(points) for d in dims]
    return [
        {**(fixed or {}), **{d.name: v for d, v in zip(dims, combo, strict=True)}}
        for combo in itertools.product(*axes)
    ]


def random_sets(
    dims: Sequence[Dim], n: int, seed: int = 0, fixed: Mapping[str, Any] | None = None
) -> list[dict[str, Any]]:
    rng = random.Random(seed)
    seen: set[tuple[Any, ...]] = set()
    out: list[dict[str, Any]] = []
    for _ in range(n * 20):
        values = tuple(d.sample(rng) for d in dims)
        if values in seen:
            continue
        seen.add(values)
        out.append({**(fixed or {}), **{d.name: v for d, v in zip(dims, values, strict=True)}})
        if len(out) == n:
            break
    return out


def score(metrics: Mapping[str, Any], objective: str, min_trades: int) -> float:
    """Comparable score; -inf when the run is unusable (too few trades, undefined)."""
    if (metrics.get("trades") or 0) < min_trades:
        return -math.inf
    v = metrics.get(objective)
    if v is None:
        return -math.inf
    return -float(v) if objective in LOWER_IS_BETTER else float(v)


def best_point(points: Iterable[SweepPoint], objective: str, min_trades: int) -> SweepPoint | None:
    scored = [(score(p.metrics, objective, min_trades), i, p) for i, p in enumerate(points)]
    scored = [s for s in scored if s[0] != -math.inf]
    if not scored:
        return None
    return max(scored, key=lambda s: (s[0], -s[1]))[2]


# ---------- running ----------


def run_one(
    cls: StrategyClass, params: Mapping[str, Any], market: Market, cfg: BacktestConfig
) -> RunResult:
    return run_backtest(
        cls(dict(params)),
        market.data,
        symbol=market.symbol,
        timeframe=market.timeframe,
        instrument=market.instrument,
        cfg=cfg,
        funding=market.funding,
    ).result


@dataclass(frozen=True)
class Task:
    params: dict[str, Any]
    lo: int = 0
    hi: int | None = None
    warmup_before: bool = False  # prepend the strategy's warm-up bars before lo
    keep_equity: bool = False


@dataclass(frozen=True)
class TaskResult:
    point: SweepPoint
    equity: list[float] | None = None
    start_ts: int | None = None


_worker: dict[str, Any] = {}


def _init_worker(cls: StrategyClass, market: Market, cfg: BacktestConfig) -> None:
    _worker.update(cls=cls, market=market, cfg=cfg)


def _run_task(task: Task) -> TaskResult:
    cls: StrategyClass = _worker["cls"]
    market: Market = _worker["market"]
    cfg: BacktestConfig = _worker["cfg"]
    try:
        strategy = cls(task.params)
        hi = len(market) if task.hi is None else task.hi
        lo = task.lo
        if task.warmup_before:
            lo = max(0, lo - strategy.warmup_bars)
        part = market.slice(lo, hi)
        res = run_backtest(
            strategy,
            part.data,
            symbol=part.symbol,
            timeframe=part.timeframe,
            instrument=part.instrument,
            cfg=cfg,
            funding=part.funding,
        ).result
    except Exception as e:  # a bad parameter set must not stop the sweep
        return TaskResult(
            SweepPoint(params=task.params, metrics={}, error=f"{type(e).__name__}: {e}")
        )
    point = SweepPoint(params=strategy.params.model_dump(), metrics=res.metrics)
    if task.keep_equity:
        return TaskResult(point, res.equity, res.start_ts)
    return TaskResult(point)


def default_workers() -> int:
    return max(1, (os.cpu_count() or 2) - 1)


class SweepRunner:
    """Runs tasks for one strategy class on one market, in-process or in a pool."""

    def __init__(
        self, cls: StrategyClass, market: Market, cfg: BacktestConfig, workers: int | None = None
    ) -> None:
        self.cls, self.market, self.cfg = cls, market, cfg
        self.workers = workers if workers is not None else default_workers()
        self._pool: ProcessPoolExecutor | None = None

    def __enter__(self) -> SweepRunner:
        if self.workers > 1:
            self._pool = ProcessPoolExecutor(
                max_workers=self.workers,
                initializer=_init_worker,
                initargs=(self.cls, self.market, self.cfg),
            )
        else:
            _init_worker(self.cls, self.market, self.cfg)
        return self

    def __exit__(self, *exc: object) -> None:
        if self._pool:
            self._pool.shutdown(cancel_futures=True)
            self._pool = None

    def run(
        self, tasks: Sequence[Task], on_done: Callable[[int, int], None] | None = None
    ) -> list[TaskResult]:
        out: list[TaskResult] = []
        if self._pool is None:
            for i, t in enumerate(tasks):
                out.append(_run_task(t))
                if on_done:
                    on_done(i + 1, len(tasks))
            return out
        chunk = max(1, len(tasks) // (self.workers * 4))
        for i, r in enumerate(self._pool.map(_run_task, tasks, chunksize=chunk)):
            out.append(r)
            if on_done:
                on_done(i + 1, len(tasks))
        return out


def run_sweep(
    cls: StrategyClass,
    param_sets: Sequence[Mapping[str, Any]],
    market: Market,
    cfg: BacktestConfig,
    *,
    workers: int | None = None,
    on_done: Callable[[int, int], None] | None = None,
) -> list[SweepPoint]:
    with SweepRunner(cls, market, cfg, workers) as runner:
        results = runner.run([Task(dict(p)) for p in param_sets], on_done)
    return [r.point for r in results]
