"""Robustness checks beyond one backtest: do nearby parameters also work, and
how bad could the drawdown plausibly get with the same trades in another order."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np
from pydantic import BaseModel

from incubator.core.models import Trade
from incubator.evaluation.sweep import Dim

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
