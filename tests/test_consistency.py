"""Period buckets, consistency metric/objective, market types and scorecards."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from incubator.evaluation.consistency import period_buckets, period_stats
from incubator.evaluation.sweep import score

H = 3_600_000


def hourly(start: str, end: str) -> np.ndarray:
    idx = pd.date_range(start, end, freq="1h")
    return idx.as_unit("ms").asi8.astype("int64")


def quarterly_equity(ts: np.ndarray, rets_by_quarter: dict[str, float], start: float = 1000.0):
    """Equity that jumps at each quarter's last bar by that quarter's return."""
    q = pd.to_datetime(ts, unit="ms").to_period("Q").astype(str)
    eq = np.empty(len(ts))
    cur = start
    for i in range(len(ts)):
        last = i == len(ts) - 1 or q[i + 1] != q[i]
        if last:
            cur *= 1 + rets_by_quarter.get(q[i], 0.0)
        eq[i] = cur
    return eq


TS = hourly("2023-01-01", "2024-12-31 23:00")
QUARTERS = [f"{y}Q{n}" for y in (2023, 2024) for n in (1, 2, 3, 4)]
STEADY = quarterly_equity(TS, dict.fromkeys(QUARTERS, 0.02))
SPIKY = quarterly_equity(TS, {"2024Q2": 1.02**8 - 1})
FLAT = np.full(len(TS), 1000.0)
LOSING = quarterly_equity(TS, dict.fromkeys(QUARTERS, -0.01))


def stats(eq: np.ndarray, ts: np.ndarray = TS) -> dict:
    return period_stats(period_buckets(ts, eq, 1000.0))


def test_quarters_and_partial_quarter_dropped() -> None:
    ts = hourly("2023-02-20", "2024-12-31 23:00")
    b = period_buckets(ts, np.full(len(ts), 1000.0), 1000.0, "quarter")
    assert len(b) == 7
    assert b[0].start_ts == int(pd.Timestamp("2023-04-01").value // 1_000_000)


def test_bucket_returns_and_pnl() -> None:
    b = period_buckets(TS, STEADY, 1000.0)
    assert len(b) == 8
    assert all(x.ret == pytest.approx(0.02) for x in b)
    assert b[0].pnl == pytest.approx(20.0)


def test_steady_beats_spiky_with_same_total() -> None:
    assert STEADY[-1] == pytest.approx(SPIKY[-1])
    assert stats(STEADY)["consistency"] > stats(SPIKY)["consistency"]
    assert stats(SPIKY)["top_period_share"] == pytest.approx(1.0)
    assert stats(STEADY)["profitable_periods"] == 1.0


def test_idle_is_not_rewarded() -> None:
    s = stats(FLAT)
    assert s["profitable_periods"] == 0
    assert s["consistency"] < stats(STEADY)["consistency"]


def test_top_share_fails_when_total_profit_not_positive() -> None:
    assert stats(LOSING)["top_period_share"] is None
    assert stats(FLAT)["top_period_share"] is None
    assert stats(LOSING)["worst_period"] == pytest.approx(-0.01)


def test_short_window_uses_months_and_tiny_window_is_unranked() -> None:
    ts90 = hourly("2023-01-01", "2023-03-31 23:00")
    assert len(period_buckets(ts90, np.full(len(ts90), 1000.0), 1000.0)) == 3
    ts10 = hourly("2023-01-01", "2023-01-10")
    s = stats(np.full(len(ts10), 1000.0), ts10)
    assert s["consistency"] is None and s["n_periods"] == 0


def test_compute_metrics_includes_consistency_keys() -> None:
    from incubator.backtest.config import BacktestConfig
    from incubator.core.timeframes import Timeframe
    from incubator.evaluation.market import Market
    from incubator.evaluation.sweep import run_one
    from incubator.strategies.ma_cross import MaCross
    from tests.helpers import instrument, random_walk

    df = random_walk(6000, seed=3)
    m = Market("BTCUSDT", Timeframe.H1, df, instrument())
    res = run_one(MaCross, {"fast": 10, "slow": 40}, m, BacktestConfig())
    for k in ("consistency", "profitable_periods", "top_period_share", "worst_period", "n_periods"):
        assert k in res.metrics


def test_sweep_ranks_by_consistency() -> None:
    assert score({"trades": 50, "consistency": 0.01}, "consistency", 10) == 0.01
    assert score({"trades": 50, "consistency": None}, "consistency", 10) == -math.inf


def test_default_objective_is_consistency() -> None:
    from incubator.core.config import EvaluationConfig

    assert EvaluationConfig().objective == "consistency"
