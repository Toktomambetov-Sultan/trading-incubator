"""Robustness checks beyond one backtest: do nearby parameters also work, and
how bad could the drawdown plausibly get with the same trades in another order."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np
from pydantic import BaseModel

from incubator.core.config import GatesConfig
from incubator.core.models import Trade
from incubator.evaluation.consistency import Scorecard
from incubator.evaluation.sweep import Dim
from incubator.registry.repo import GateCheck

NEIGHBOUR_FRACTION = 0.10  # move = 10% of the range when a parameter has no step


class NeighbourResult(BaseModel):
    params: dict[str, Any]
    changed: str  # e.g. "fast +5"
    total_return: float | None
    objective: float | None


def neighbours(params: Mapping[str, Any], space: Mapping[str, Dim]) -> list[dict[str, Any]]:
    """For each sweepable numeric parameter, the set with that parameter moved one
    step down and one step up (10% of its range without a step), clamped to the
    range. Variants equal to the original are dropped; other parameters are kept."""
    out: list[dict[str, Any]] = []
    for name, dim in space.items():
        if name not in params or isinstance(params[name], bool):
            continue
        x = params[name]
        delta = dim.step or NEIGHBOUR_FRACTION * (dim.high - dim.low)
        if dim.is_int:
            delta = max(1, round(delta))
        for sign in (-1, 1):
            v = dim.snap(x + sign * delta)
            if v != x:
                out.append({**params, name: v})
    return out


def changed_label(base: Mapping[str, Any], variant: Mapping[str, Any]) -> str:
    for k, v in variant.items():
        if base.get(k) != v:
            d = v - base[k]
            return f"{k} {'+' if d > 0 else ''}{d:g}"
    return "none"


def trade_returns(
    trades: Sequence[Trade],
    equity_ts: Sequence[int],
    equity: Sequence[float],
    initial: float,
) -> list[float]:
    """Each trade's net PnL as a fraction of the equity just before it opened."""
    ts = np.asarray(equity_ts, dtype="int64")
    eq = np.asarray(equity, dtype="float64")
    out = []
    for t in trades:
        i = int(np.searchsorted(ts, t.entry_ts, side="left")) - 1
        before = float(eq[i]) if i >= 0 else initial
        out.append(t.net_pnl / before if before > 0 else 0.0)
    return out


def mc_drawdowns(
    trade_rets: Sequence[float], samples: int = 1000, seed: int = 0
) -> tuple[float, float]:
    """Bootstrap the trade sequence (with replacement), compound it and return the
    (median, 95th percentile) of the max drawdowns."""
    r = np.asarray(trade_rets, dtype="float64")
    if len(r) == 0:
        return 0.0, 0.0
    rng = np.random.default_rng(seed)
    paths = np.cumprod(1 + rng.choice(r, size=(samples, len(r)), replace=True), axis=1)
    paths = np.concatenate([np.ones((samples, 1)), paths], axis=1)
    peaks = np.maximum.accumulate(paths, axis=1)
    dd = (1 - paths / peaks).max(axis=1)
    return float(np.median(dd)), float(np.percentile(dd, 95))


class RobustnessReport(BaseModel):
    version_id: int
    created_ts: int
    scorecards: dict[str, Scorecard]
    deflated_sharpe: float | None
    trials: int
    neighbours: list[NeighbourResult]
    chosen_objective: float | None
    mc_drawdown_median: float
    mc_drawdown_p95: float
    checks: list[GateCheck]
    passed: bool
    passing_symbols: list[str]


def symbols_check(own: str, passing: Sequence[str], min_symbols: int) -> GateCheck:
    ok = len(passing) >= min_symbols and own in passing
    return GateCheck(
        name="consistent symbols",
        passed=ok,
        value=len(passing),
        threshold=f">= {min_symbols}, including {own}",
        detail=", ".join(passing) or "none",
    )


def robustness_checks(
    own: str,
    passing: Sequence[str],
    dsr: float | None,
    neighbours: Sequence[NeighbourResult],
    chosen_objective: float | None,
    mc_p95: float,
    cfg: GatesConfig,
) -> list[GateCheck]:
    checks = [
        symbols_check(own, passing, cfg.g2_min_symbols),
        GateCheck(
            name="deflated Sharpe",
            passed=dsr is not None and dsr >= cfg.g2_min_deflated_sharpe,
            value=dsr,
            threshold=f">= {cfg.g2_min_deflated_sharpe:g}",
        ),
    ]
    if neighbours:
        prof = sum(1 for n in neighbours if (n.total_return or 0) > 0) / len(neighbours)
        checks.append(
            GateCheck(
                name="neighbours profitable",
                passed=prof >= cfg.g2_min_neighbours_profitable,
                value=prof,
                threshold=f">= {cfg.g2_min_neighbours_profitable:g}",
                detail=f"{len(neighbours)} parameter sets one step away",
            )
        )
        objs = [n.objective for n in neighbours if n.objective is not None]
        if chosen_objective is None or chosen_objective <= 0 or not objs:
            ratio, detail = None, "the chosen parameters' objective is not positive"
        else:
            ratio, detail = float(np.median(objs)) / chosen_objective, ""
        checks.append(
            GateCheck(
                name="neighbour objective ratio",
                passed=ratio is not None and ratio >= cfg.g2_min_neighbour_ratio,
                value=ratio,
                threshold=f">= {cfg.g2_min_neighbour_ratio:g}",
                detail=detail,
            )
        )
    else:
        checks.append(
            GateCheck(
                name="neighbours profitable",
                passed=True,
                detail="the strategy has no sweepable numeric parameters",
            )
        )
    checks.append(
        GateCheck(
            name="Monte Carlo drawdown p95",
            passed=mc_p95 <= cfg.g2_max_mc_drawdown,
            value=mc_p95,
            threshold=f"<= {cfg.g2_max_mc_drawdown:g}",
        )
    )
    return checks


def return_moments(equity: Sequence[float], initial: float) -> tuple[float, int, float, float]:
    """Per-bar Sharpe, number of returns, skew and (Pearson) kurtosis of an equity curve."""
    eq = np.concatenate([[initial], np.asarray(equity, dtype="float64")])
    r = np.diff(eq) / eq[:-1]
    if len(r) < 3 or r.std() == 0:
        return 0.0, len(r), 0.0, 3.0
    z = (r - r.mean()) / r.std()
    return float(r.mean() / r.std(ddof=1)), len(r), float((z**3).mean()), float((z**4).mean())
