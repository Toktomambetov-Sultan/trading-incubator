"""Consistency over time: calendar-period returns, the `consistency` objective,
market types and the per-symbol scorecard used by gate G2.

A strategy that made its money in one stretch of the market ("seasonal fit")
shows up here as few profitable periods or one period carrying the profit.
"""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

import numpy as np
import pandas as pd

DAY_MS = 86_400_000
QUARTERS_FROM_DAYS = 180  # "auto": quarters when the span covers at least this many days
TOP_SHARE_LIMIT = 0.30  # objective penalty starts above this share of the profit


@dataclass(frozen=True)
class Bucket:
    start_ts: int  # period start (UTC ms)
    end_ts: int  # period end, exclusive
    ret: float
    pnl: float


def period_buckets(
    ts: np.ndarray,
    equity: np.ndarray,
    initial: float,
    unit: Literal["quarter", "month", "auto"] = "auto",
) -> list[Bucket]:
    """Returns per UTC calendar period. A period covered by less than half its
    length (the first/last partial ones) is dropped."""
    ts = np.asarray(ts, dtype="int64")
    equity = np.asarray(equity, dtype="float64")
    if len(ts) == 0:
        return []
    if unit == "auto":
        unit = "quarter" if ts[-1] - ts[0] >= QUARTERS_FROM_DAYS * DAY_MS else "month"
    freq = "Q" if unit == "quarter" else "M"
    step = int(np.median(np.diff(ts))) if len(ts) > 1 else 0
    periods = pd.PeriodIndex(pd.to_datetime(ts, unit="ms"), freq=freq)
    codes, uniques = pd.factorize(periods)
    out: list[Bucket] = []
    bounds = np.flatnonzero(np.diff(codes)) + 1
    starts = np.concatenate([[0], bounds])
    ends = np.concatenate([bounds, [len(ts)]])
    for i0, i1 in zip(starts, ends, strict=True):
        per = uniques[codes[i0]]
        p_start = int(per.start_time.value // 1_000_000)
        p_end = int((per.end_time.value + 1) // 1_000_000)
        covered = (int(ts[i1 - 1]) - int(ts[i0]) + step) / (p_end - p_start)
        if covered < 0.5:
            continue
        before = float(equity[i0 - 1]) if i0 > 0 else initial
        after = float(equity[i1 - 1])
        ret = after / before - 1 if before > 0 else -1.0
        out.append(Bucket(p_start, p_end, ret, after - before))
    return out


def consistency_score(rets: Sequence[float], top_share: float | None) -> float | None:
    """Higher = steadier. Positive only when the median period is profitable and
    total profit is positive; scaled by the share of profitable periods and
    penalised when one period carries more than 30% of the profit. Otherwise
    median - share of unprofitable periods, which is always below any positive
    score. None with fewer than 2 periods (not enough to judge)."""
    if len(rets) < 2:
        return None
    m = statistics.median(rets)
    p = sum(1 for r in rets if r > 0) / len(rets)
    if m > 0 and top_share is not None:
        return m * p * min(1.0, TOP_SHARE_LIMIT / top_share)
    return m - (1 - p)


def period_stats(buckets: Sequence[Bucket]) -> dict[str, float | None]:
    if not buckets:
        return {
            "n_periods": 0.0,
            "profitable_periods": None,
            "top_period_share": None,
            "worst_period": None,
            "median_period": None,
            "consistency": None,
        }
    rets = [b.ret for b in buckets]
    total = sum(b.pnl for b in buckets)
    top = max(b.pnl for b in buckets) / total if total > 0 else None
    return {
        "n_periods": float(len(buckets)),
        "profitable_periods": sum(1 for r in rets if r > 0) / len(rets),
        "top_period_share": top,
        "worst_period": min(rets),
        "median_period": statistics.median(rets),
        "consistency": consistency_score(rets, top),
    }
