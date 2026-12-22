"""Walk-forward validation: rolling train/test windows over the tuning period.

For each fold, every candidate parameter set is backtested on the train
window; the best one (by the objective) is then run on the following test
window, which it has never seen. The test windows do not overlap, so stitching
them gives one out-of-sample equity curve.

    |--- train 1 ---|-t1-|
         |--- train 2 ---|-t2-|
              |--- train 3 ---|-t3-|

Test windows are run with the strategy's warm-up bars taken from just before
the window, so indicators are ready but no trade happens before the window.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from incubator.backtest.config import BacktestConfig
from incubator.core.timeframes import Timeframe
from incubator.evaluation.market import Market
from incubator.evaluation.metrics import YEAR_MS
from incubator.evaluation.sweep import StrategyClass, SweepRunner, Task, best_point


@dataclass
class Fold:
    index: int
    train: tuple[int, int]  # bar positions [lo, hi)
    test: tuple[int, int]
    train_ts: tuple[int, int] = (0, 0)
    test_ts: tuple[int, int] = (0, 0)
    best_params: dict[str, Any] | None = None
    is_metrics: dict[str, Any] = field(default_factory=dict)
    oos_metrics: dict[str, Any] = field(default_factory=dict)
    valid_points: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "train_ts": list(self.train_ts),
            "test_ts": list(self.test_ts),
            "best_params": self.best_params,
            "is_metrics": self.is_metrics,
            "oos_metrics": self.oos_metrics,
            "valid_points": self.valid_points,
        }


@dataclass
class WalkForwardOutcome:
    folds: list[Fold]
    is_sharpe: float | None  # mean in-sample Sharpe of the chosen parameter sets
    oos_sharpe: float | None  # Sharpe of the stitched out-of-sample equity
    oos_return: float | None  # compounded return over all test windows
    oos_equity_ts: list[int] = field(default_factory=list)
    oos_equity: list[float] = field(default_factory=list)

    @property
    def ratio(self) -> float | None:
        if self.is_sharpe is None or self.oos_sharpe is None or self.is_sharpe <= 0:
            return None
        return self.oos_sharpe / self.is_sharpe


def make_folds(n: int, folds: int, train_ratio: float) -> list[Fold]:
    """Split n bars into `folds` rolling windows; train is train_ratio x test long."""
    if folds < 1 or train_ratio <= 0:
        raise ValueError("folds must be >= 1 and train_ratio > 0")
    test = int(n / (train_ratio + folds))
    train = int(test * train_ratio)
    if test < 2 or train < 2:
        raise ValueError(f"{n} bars is too little data for {folds} folds")
    start = n - (train + folds * test)  # align the last test window with the end
    out = []
    for i in range(folds):
        a = start + i * test
        out.append(Fold(i, (a, a + train), (a + train, a + train + test)))
    return out


def _sharpe(rets: np.ndarray, tf: Timeframe) -> float | None:
    if len(rets) < 2:
        return None
    sd = rets.std(ddof=1)
    if sd <= 0 or math.isnan(sd):
        return None
    return float(rets.mean() / sd * math.sqrt(YEAR_MS / tf.ms))


def walk_forward(
    cls: StrategyClass,
    market: Market,
    cfg: BacktestConfig,
    param_sets: Sequence[Mapping[str, Any]],
    *,
    folds: int = 5,
    train_ratio: float = 3.0,
    objective: str = "sharpe",
    min_trades: int = 10,
    workers: int | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> WalkForwardOutcome:
    plan = make_folds(len(market), folds, train_ratio)
    ts = market.data["ts"].to_numpy()
    for f in plan:
        f.train_ts = (int(ts[f.train[0]]), int(ts[f.train[1] - 1]))
        f.test_ts = (int(ts[f.test[0]]), int(ts[f.test[1] - 1]))

    oos_rets: list[np.ndarray] = []
    eq_ts: list[int] = []
    eq: list[float] = []
    growth = 1.0
    with SweepRunner(cls, market, cfg, workers) as runner:
        for f in plan:
            tasks = [Task(dict(p), f.train[0], f.train[1]) for p in param_sets]
            points = [r.point for r in runner.run(tasks)]
            f.valid_points = sum(1 for p in points if not p.error)
            best = best_point(points, objective, min_trades)
            if best is None:
                if on_progress:
                    on_progress(f"fold {f.index + 1}/{len(plan)}: no usable parameter set")
                continue
            f.best_params, f.is_metrics = best.params, best.metrics
            (res,) = runner.run(
                [Task(best.params, f.test[0], f.test[1], warmup_before=True, keep_equity=True)]
            )
            f.oos_metrics = res.point.metrics
            if res.equity:
                e = np.asarray(res.equity)
                start_eq = np.concatenate([[cfg.initial_capital], e])
                oos_rets.append(np.diff(start_eq) / start_eq[:-1])
                growth *= e[-1] / cfg.initial_capital
                tf_ms = market.timeframe.ms
                first = res.start_ts or f.test_ts[0]
                scale = eq[-1] / cfg.initial_capital if eq else 1.0
                eq_ts.extend(first + i * tf_ms for i in range(len(e)))
                eq.extend((e * scale).tolist())
            if on_progress:
                is_s, oos_s = f.is_metrics.get(objective), f.oos_metrics.get(objective)
                on_progress(
                    f"fold {f.index + 1}/{len(plan)}: best {f.best_params}  "
                    f"in-sample {objective} {_fmt(is_s)}  out-of-sample {_fmt(oos_s)}"
                )

    chosen = [f for f in plan if f.best_params is not None]
    is_vals = [f.is_metrics.get("sharpe") for f in chosen]
    is_clean = [float(v) for v in is_vals if v is not None]
    is_sharpe = float(np.mean(is_clean)) if is_clean else None
    oos_sharpe = _sharpe(np.concatenate(oos_rets), market.timeframe) if oos_rets else None
    return WalkForwardOutcome(
        folds=plan,
        is_sharpe=is_sharpe,
        oos_sharpe=oos_sharpe,
        oos_return=growth - 1 if oos_rets else None,
        oos_equity_ts=eq_ts,
        oos_equity=eq,
    )


def _fmt(v: Any) -> str:
    return "n/a" if v is None else f"{float(v):.3f}"
