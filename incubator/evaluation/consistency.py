"""Consistency over time: calendar-period returns, the `consistency` objective,
market types, seasonality by calendar month and the per-symbol scorecard used by
gate G2.

A strategy that made its money in one stretch of the market ("seasonal fit")
shows up here as few profitable periods or one period carrying the profit.
"""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel

from incubator.core.config import GatesConfig
from incubator.registry.repo import GateCheck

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
    min(median, 0) - share of unprofitable periods, which is always below zero
    (a positive median with a losing total still scores negative). None with
    fewer than 2 periods (not enough to judge)."""
    if len(rets) < 2:
        return None
    m = statistics.median(rets)
    p = sum(1 for r in rets if r > 0) / len(rets)
    if m > 0 and top_share is not None:
        return m * p * min(1.0, TOP_SHARE_LIMIT / top_share)
    return min(m, 0.0) - (1 - p)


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


# ---------- seasonality ----------


def calendar_months(ts: np.ndarray, equity: np.ndarray, initial: float) -> list[dict[str, Any]]:
    """Profit grouped by calendar month over all years (all Januaries together, ...).
    One entry per month 1..12: compounded return, summed pnl, and how many years of
    that month the history covers (0 = not covered)."""
    out: list[dict[str, Any]] = [
        {"month": m, "ret": 0.0, "pnl": 0.0, "years": 0} for m in range(1, 13)
    ]
    growth = [1.0] * 12
    for b in period_buckets(ts, equity, initial, "month"):
        m = pd.Timestamp(b.start_ts, unit="ms").month
        e = out[m - 1]
        e["pnl"] += b.pnl
        e["years"] += 1
        growth[m - 1] *= 1 + b.ret
    for e, g in zip(out, growth, strict=True):
        e["ret"] = g - 1
    return out


def seasonality_checks(seasons: Sequence[dict[str, Any]], cfg: GatesConfig) -> list[GateCheck]:
    covered = [s for s in seasons if s["years"] > 0]
    total = sum(s["pnl"] for s in covered)
    top = max((s["pnl"] for s in covered), default=0.0) / total if total > 0 else None
    best = max(covered, key=lambda s: s["pnl"], default=None)
    prof = sum(1 for s in covered if s["pnl"] > 0) / len(covered) if covered else None
    return [
        GateCheck(
            name="top calendar month share",
            passed=top is not None and top <= cfg.g2_max_calendar_month_share,
            value=top,
            threshold=f"<= {cfg.g2_max_calendar_month_share:g}",
            detail=(
                "total profit is not positive"
                if top is None
                else f"best: {MONTH_NAMES[best['month'] - 1] if best else '?'}"
            ),
        ),
        GateCheck(
            name="profitable calendar months",
            passed=prof is not None and prof >= cfg.g2_min_profitable_calendar_months,
            value=prof,
            threshold=f">= {cfg.g2_min_profitable_calendar_months:g}",
            detail=f"{len(covered)} calendar months covered",
        ),
    ]


MONTH_NAMES = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


# ---------- market types ----------


def label_market_types(
    candles: pd.DataFrame, window_days: int = 30, threshold: float = 0.10
) -> pd.Series:
    """Label each UTC day of the symbol by its trailing `window_days` return:
    "up" above +threshold, "down" below -threshold, else "sideways". Days before
    a full window are dropped. Index: day (naive UTC midnight)."""
    close = pd.Series(
        candles["close"].to_numpy(dtype="float64"),
        index=pd.to_datetime(candles["ts"].to_numpy(dtype="int64"), unit="ms"),
    )
    daily = close.resample("1D").last().dropna()
    trailing = (daily / daily.shift(window_days) - 1).dropna()
    labels = np.where(
        trailing > threshold, "up", np.where(trailing < -threshold, "down", "sideways")
    )
    return pd.Series(labels, index=trailing.index, name="market_type")


class MarketTypeResult(BaseModel):
    label: str
    days: int
    ret: float
    judged: bool
    passed: bool | None


class Scorecard(BaseModel):
    symbol: str
    quarters: list[dict[str, Any]]  # start_ts, end_ts, ret, pnl, holdout
    stats: dict[str, float | None]
    market_types: list[MarketTypeResult]
    seasons: list[dict[str, Any]] = []  # month 1..12: ret, pnl, years (older reports: none)
    checks: list[GateCheck]
    passed: bool


def _daily_returns(ts: np.ndarray, equity: np.ndarray, initial: float) -> pd.Series:
    eq = pd.Series(
        np.asarray(equity, dtype="float64"),
        index=pd.to_datetime(np.asarray(ts, dtype="int64"), unit="ms"),
    )
    daily = eq.resample("1D").last().dropna()
    prev = daily.shift(1)
    prev.iloc[0] = initial
    return daily / prev - 1


def scorecard(
    symbol: str,
    ts: np.ndarray,
    equity: np.ndarray,
    initial: float,
    candles: pd.DataFrame,
    holdout_start_ts: int,
    cfg: GatesConfig,
) -> Scorecard:
    """Quarterly, seasonal and market-type consistency of one backtest (gate G2)."""
    buckets = period_buckets(ts, equity, initial, "quarter")
    stats = period_stats(buckets)
    quarters = [
        {
            "start_ts": b.start_ts,
            "end_ts": b.end_ts,
            "ret": b.ret,
            "pnl": b.pnl,
            "holdout": b.end_ts > holdout_start_ts,
        }
        for b in buckets
    ]
    prof, top, worst = (
        stats["profitable_periods"],
        stats["top_period_share"],
        stats["worst_period"],
    )
    checks = [
        GateCheck(
            name="profitable quarters",
            passed=prof is not None and prof >= cfg.g2_min_profitable_quarters,
            value=prof,
            threshold=f">= {cfg.g2_min_profitable_quarters:g}",
            detail=f"{len(buckets)} quarters",
        ),
        GateCheck(
            name="top quarter share",
            passed=top is not None and top <= cfg.g2_max_quarter_profit_share,
            value=top,
            threshold=f"<= {cfg.g2_max_quarter_profit_share:g}",
            detail="" if top is not None else "total profit is not positive",
        ),
        GateCheck(
            name="worst quarter",
            passed=worst is not None and worst >= cfg.g2_worst_quarter,
            value=worst,
            threshold=f">= {cfg.g2_worst_quarter:g}",
        ),
    ]
    seasons = calendar_months(ts, equity, initial)
    checks += seasonality_checks(seasons, cfg)
    labels = label_market_types(candles, cfg.g2_regime_window_days, cfg.g2_regime_threshold)
    rets = _daily_returns(ts, equity, initial)
    joined = pd.concat([rets.rename("ret"), labels], axis=1, join="inner")
    types: list[MarketTypeResult] = []
    for label in ("up", "down", "sideways"):
        r = joined.loc[joined["market_type"] == label, "ret"]
        days = len(r)
        ret = float(np.prod(1 + r.to_numpy(dtype="float64")) - 1) if days else 0.0
        judged = days >= cfg.g2_regime_min_days
        passed = (ret >= cfg.g2_min_regime_return) if judged else None
        types.append(
            MarketTypeResult(label=label, days=days, ret=ret, judged=judged, passed=passed)
        )
        if judged:
            checks.append(
                GateCheck(
                    name=f"market type {label}",
                    passed=bool(passed),
                    value=ret,
                    threshold=f">= {cfg.g2_min_regime_return:g}",
                    detail=f"{days} days",
                )
            )
    return Scorecard(
        symbol=symbol,
        quarters=quarters,
        stats=stats,
        market_types=types,
        seasons=seasons,
        checks=checks,
        passed=all(c.passed for c in checks),
    )
