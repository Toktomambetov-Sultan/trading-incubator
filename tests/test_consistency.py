"""Period buckets, consistency metric/objective, market types and scorecards."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from incubator.evaluation.consistency import (
    calendar_months,
    consistency_score,
    period_buckets,
    period_stats,
)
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


def monthly_equity(ts: np.ndarray, ret_by_month: dict[int, float], start: float = 1000.0):
    """Equity that jumps at each month's last bar by that calendar month's return."""
    m = pd.to_datetime(ts, unit="ms").to_period("M")
    eq = np.empty(len(ts))
    cur = start
    for i in range(len(ts)):
        if i == len(ts) - 1 or m[i + 1] != m[i]:
            cur *= 1 + ret_by_month.get(m[i].month, 0.0)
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


# ---------- market types and scorecard ----------

from incubator.core.config import GatesConfig  # noqa: E402
from incubator.evaluation.consistency import label_market_types, scorecard  # noqa: E402

DAY = 86_400_000


def daily_candles(closes: list[float], start: str = "2023-01-01") -> pd.DataFrame:
    ts = pd.date_range(start, periods=len(closes), freq="1D").as_unit("ms").asi8
    return pd.DataFrame({"ts": ts, "close": closes})


def ms(day: str) -> int:
    return int(pd.Timestamp(day).value // 1_000_000)


def test_market_type_labels() -> None:
    closes = (
        [100.0] * 30
        + list(np.linspace(100, 125, 31)[1:])  # days 30-59 rise to 125
        + list(np.linspace(125, 90, 31)[1:])  # days 60-89 fall to 90
        + [90.0] * 40  # days 90-129 flat
    )
    lab = label_market_types(daily_candles(closes))
    day = lambda n: pd.Timestamp("2023-01-01") + pd.Timedelta(days=n)  # noqa: E731
    assert lab.index[0] == day(30)  # needs a full 30-day window
    assert lab[day(59)] == "up"
    assert lab[day(89)] == "down"
    assert lab[day(125)] == "sideways"


def flat_candles(ts: np.ndarray, price: float = 100.0) -> pd.DataFrame:
    return pd.DataFrame({"ts": ts, "close": np.full(len(ts), price)})


def test_scorecard_passes_steady_and_fails_spiky() -> None:
    cfg = GatesConfig()
    every_month = monthly_equity(TS, dict.fromkeys(range(1, 13), 0.007))
    good = scorecard("BTCUSDT", TS, every_month, 1000.0, flat_candles(TS), ms("2024-07-01"), cfg)
    assert good.passed, [c for c in good.checks if not c.passed]
    bad = scorecard("BTCUSDT", TS, SPIKY, 1000.0, flat_candles(TS), ms("2024-07-01"), cfg)
    assert not bad.passed
    failed = {c.name for c in bad.checks if not c.passed}
    assert {"profitable quarters", "top quarter share"} <= failed


def test_flat_through_downtrend_passes_market_type() -> None:
    falling = pd.DataFrame({"ts": TS, "close": 100.0 * 0.9996 ** np.arange(len(TS))})
    card = scorecard("BTCUSDT", TS, FLAT, 1000.0, falling, ms("2024-07-01"), GatesConfig())
    down = next(m for m in card.market_types if m.label == "down")
    assert down.judged and down.passed and down.ret == pytest.approx(0.0)
    assert next(c for c in card.checks if c.name == "market type down").passed


def test_market_type_with_few_days_is_reported_not_judged() -> None:
    # flat, then a 12% drop over 20 days: the trailing 30-day return is below -10%
    # on only ~17 days
    closes = np.full(len(TS), 100.0)
    i0 = int((ms("2023-06-01") - TS[0]) // H)
    i1 = i0 + 20 * 24
    closes[i0:i1] = np.linspace(100, 88, i1 - i0)
    closes[i1:] = 88.0
    card = scorecard(
        "BTCUSDT",
        TS,
        STEADY,
        1000.0,
        pd.DataFrame({"ts": TS, "close": closes}),
        ms("2024-07-01"),
        GatesConfig(),
    )
    down = next(m for m in card.market_types if m.label == "down")
    assert down.days < 30 and down.judged is False and down.passed is None
    assert all(c.name != "market type down" for c in card.checks)


def test_scorecard_marks_holdout_quarters() -> None:
    card = scorecard(
        "BTCUSDT", TS, STEADY, 1000.0, flat_candles(TS), ms("2024-07-01"), GatesConfig()
    )
    flags = [q["holdout"] for q in card.quarters]
    assert flags == [False] * 6 + [True] * 2


def test_losing_overall_scores_below_steady_even_with_a_positive_median() -> None:
    # three +50% quarters then -99%: median +50%, but the total is a loss
    spiky_loser = consistency_score([0.5, 0.5, 0.5, -0.99], top_share=None)
    steady = consistency_score([0.02, 0.02, 0.02, 0.02], top_share=0.25)
    assert spiky_loser is not None and steady is not None
    assert spiky_loser < 0 < steady


# ---------- seasonality by calendar month ----------


def test_calendar_months_group_the_same_month_across_years() -> None:
    eq = monthly_equity(TS, {1: 0.10})
    seasons = calendar_months(TS, eq, 1000.0)
    assert [m["month"] for m in seasons] == list(range(1, 13))
    jan = seasons[0]
    assert jan["years"] == 2 and jan["ret"] == pytest.approx(1.1 * 1.1 - 1)
    assert jan["pnl"] == pytest.approx(100 + 110)
    assert all(m["pnl"] == pytest.approx(0) for m in seasons[1:])


def test_scorecard_fails_a_strategy_that_only_earns_in_one_calendar_month() -> None:
    october_only = monthly_equity(TS, {10: 0.05})
    card = scorecard(
        "BTCUSDT", TS, october_only, 1000.0, flat_candles(TS), ms("2024-07-01"), GatesConfig()
    )
    checks = {c.name: c for c in card.checks}
    top = checks["top calendar month share"]
    assert not top.passed and top.value == pytest.approx(1.0)
    prof = checks["profitable calendar months"]
    assert not prof.passed and prof.value == pytest.approx(1 / 12)
    assert len(card.seasons) == 12 and not card.passed


def test_scorecard_seasonality_passes_an_even_spread() -> None:
    every_month = monthly_equity(TS, dict.fromkeys(range(1, 13), 0.007))
    card = scorecard(
        "BTCUSDT", TS, every_month, 1000.0, flat_candles(TS), ms("2024-07-01"), GatesConfig()
    )
    checks = {c.name: c for c in card.checks}
    assert checks["top calendar month share"].passed
    assert checks["top calendar month share"].value == pytest.approx(1 / 12, rel=0.1)
    assert checks["profitable calendar months"].passed


def test_top_calendar_month_share_fails_when_the_total_is_a_loss() -> None:
    card = scorecard(
        "BTCUSDT", TS, LOSING, 1000.0, flat_candles(TS), ms("2024-07-01"), GatesConfig()
    )
    top = next(c for c in card.checks if c.name == "top calendar month share")
    assert not top.passed and top.value is None and "not positive" in top.detail


def test_gate_config_has_seasonality_thresholds() -> None:
    cfg = GatesConfig()
    assert cfg.g2_max_calendar_month_share == 0.25
    assert cfg.g2_min_profitable_calendar_months == 0.5
