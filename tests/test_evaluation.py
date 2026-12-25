"""Sweeps, walk-forward, gates and the registry-backed promotion pipeline."""

from __future__ import annotations

import itertools
import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from incubator.backtest.config import BacktestConfig
from incubator.core.config import AppConfig, DataConfig, GatesConfig
from incubator.core.models import DatasetKey
from incubator.core.timeframes import Timeframe
from incubator.data.store import MarketStore
from incubator.evaluation import gates
from incubator.evaluation.market import Market, holdout_index, split_holdout, with_warmup
from incubator.evaluation.robustness import RobustnessReport, symbols_check
from incubator.evaluation.service import Evaluator
from incubator.evaluation.sweep import (
    Dim,
    best_point,
    grid,
    param_space,
    parse_range,
    random_sets,
    run_sweep,
    score,
)
from incubator.evaluation.walkforward import make_folds, walk_forward
from incubator.paper.store import PaperStore
from incubator.registry.repo import GateCheck, GateResult, Registry, SweepPoint
from incubator.strategies.ma_cross import MaCross
from tests.helpers import T0, H, instrument, random_walk


def trending(n: int, seed: int = 3, drift: float = 0.0008) -> pd.DataFrame:
    """Up-trending prices with waves, so a long-only MA cross makes money."""
    rng = np.random.default_rng(seed)
    t = np.arange(n)
    log_p = drift * t + 0.04 * np.sin(t / 40) + np.cumsum(rng.normal(0, 0.002, n))
    close = 20_000 * np.exp(log_p)
    open_ = np.concatenate([[close[0]], close[:-1]])
    spread = np.abs(rng.normal(0, 0.001, n)) * close
    return pd.DataFrame(
        {
            "ts": T0 + t * H,
            "open": open_.round(1),
            "high": (np.maximum(open_, close) + spread).round(1),
            "low": (np.minimum(open_, close) - spread).round(1),
            "close": close.round(1),
            "volume": 1.0,
            "turnover": close,
        }
    )


def market(df: pd.DataFrame, symbol: str = "BTCUSDT") -> Market:
    return Market(symbol, Timeframe.H1, df, instrument())


# ---------- parameter spaces ----------


def test_param_space_reads_declared_ranges() -> None:
    dims = param_space(MaCross)
    assert set(dims) == {"fast", "slow", "atr_period", "stop_atr", "allocation"}
    assert dims["fast"] == Dim("fast", 5, 100, 5, True)
    assert not dims["stop_atr"].is_int


def test_snap_respects_step_and_bounds() -> None:
    d = Dim("x", 10, 50, 5, True)
    assert d.snap(12.4) == 10 and d.snap(13) == 15 and d.snap(99) == 50 and d.snap(-1) == 10
    assert d.points(5) == [10, 20, 30, 40, 50]
    f = Dim("y", 0.5, 1.0, None, False)
    assert f.points(3) == [0.5, 0.75, 1.0]


def test_grid_is_cartesian_product_with_fixed_values() -> None:
    dims = [Dim("a", 1, 3, 1, True), Dim("b", 0, 1, None, False)]
    sets = grid(dims, 3, {"c": True})
    assert len(sets) == 9
    assert {"a": 1, "b": 0.5, "c": True} in sets


def test_random_sets_are_unique_and_in_range() -> None:
    dims = list(param_space(MaCross).values())
    sets = random_sets(dims, 150, seed=1)
    assert len(sets) == 150
    assert len({tuple(sorted(s.items())) for s in sets}) == 150
    for s in sets:
        assert 5 <= s["fast"] <= 100 and s["fast"] % 5 == 0
        MaCross(s)  # every set is a valid parameter set
    assert random_sets(dims, 10, seed=1) == sets[:10]  # seeded


def test_parse_range() -> None:
    dims = param_space(MaCross)
    assert parse_range("fast=10:30", dims) == Dim("fast", 10, 30, 5, True)
    assert parse_range("stop_atr=1:2:0.25", dims).step == 0.25
    for bad in ["fast", "nope=1:2", "fast=30:10", "fast=1:30"]:
        with pytest.raises(ValueError):
            parse_range(bad, dims)


def test_score_and_best_point() -> None:
    assert score({"trades": 5, "sharpe": 2.0}, "sharpe", 10) == -math.inf
    assert score({"trades": 50, "sharpe": None}, "sharpe", 10) == -math.inf
    assert score({"trades": 50, "max_drawdown": 0.2}, "max_drawdown", 0) == -0.2
    pts = [
        SweepPoint(params={"i": 0}, metrics={"trades": 50, "sharpe": 1.0}),
        SweepPoint(params={"i": 1}, metrics={"trades": 3, "sharpe": 9.0}),
        SweepPoint(params={"i": 2}, metrics={"trades": 50, "sharpe": 1.5}),
        SweepPoint(params={"i": 3}, metrics={}, error="boom"),
    ]
    best = best_point(pts, "sharpe", 10)
    assert best is not None and best.params == {"i": 2}
    assert best_point(pts[1:2], "sharpe", 10) is None


# ---------- sweeps ----------


def test_sweep_parallel_matches_serial() -> None:
    m = market(random_walk(1500, seed=5))
    sets = [{"fast": f, "slow": s} for f in (5, 10, 20) for s in (40, 80)]
    serial = run_sweep(MaCross, sets, m, BacktestConfig(), workers=1)
    parallel = run_sweep(MaCross, sets, m, BacktestConfig(), workers=2)
    assert [p.params for p in serial] == [p.params for p in parallel]
    assert [p.metrics for p in serial] == [p.metrics for p in parallel]
    assert all(p.error is None for p in serial)


def test_sweep_reports_bad_parameter_sets_without_stopping() -> None:
    m = market(random_walk(400))
    pts = run_sweep(MaCross, [{"fast": 10}, {"fast": 10_000}], m, BacktestConfig(), workers=1)
    assert pts[0].error is None
    assert pts[1].error is not None and "ValidationError" in pts[1].error


# ---------- splits and walk-forward ----------


def test_holdout_split() -> None:
    m = market(random_walk(1000))
    tune, hold = split_holdout(m, 0.2)
    assert len(tune) == 800 and len(hold) == 200
    assert tune.end_ts < hold.start_ts
    assert holdout_index(10, 0) == 10
    part, warm = with_warmup(m, 800, 1000, 50)
    assert len(part) == 250 and warm == 50 and int(part.data["ts"].iloc[50]) == hold.start_ts


@pytest.mark.parametrize("n,folds,ratio", [(1000, 5, 3.0), (777, 3, 2.0), (100, 1, 1.0)])
def test_folds_roll_and_do_not_overlap(n: int, folds: int, ratio: float) -> None:
    fs = make_folds(n, folds, ratio)
    assert len(fs) == folds
    assert fs[-1].test[1] == n  # the last test window ends at the end of the data
    for a, b in itertools.pairwise(fs):
        assert a.test[1] == b.test[0]  # test windows are back to back
        assert b.train[0] - a.train[0] == a.test[1] - a.test[0]  # rolling by one test length
    for f in fs:
        assert f.train[1] == f.test[0] and f.train[0] >= 0
    with pytest.raises(ValueError):
        make_folds(10, 5, 3)


def test_walk_forward_scores_only_on_unseen_windows() -> None:
    m = market(trending(3000))
    sets = [{"fast": f, "slow": s, "allow_short": False} for f in (10, 20) for s in (50, 100)]
    out = walk_forward(
        MaCross, m, BacktestConfig(), sets, folds=3, train_ratio=2, min_trades=1, workers=1
    )
    assert len(out.folds) == 3
    ts = m.data["ts"].to_numpy()
    for f in out.folds:
        assert f.best_params is not None
        assert f.best_params in [MaCross(s).params.model_dump() for s in sets]
        assert f.train_ts[1] < f.test_ts[0]
    # the stitched out-of-sample curve covers exactly the test windows
    test_bars = sum(f.test[1] - f.test[0] for f in out.folds)
    assert len(out.oos_equity) == test_bars
    assert out.oos_equity_ts[0] == int(ts[out.folds[0].test[0]])
    assert out.is_sharpe is not None and out.oos_sharpe is not None


# ---------- gates ----------


def test_g1_checks_each_condition() -> None:
    cfg = GatesConfig()
    good = {
        "trades": 150,
        "years": 3,
        "total_return": 0.4,
        "profit_factor": 1.5,
        "max_drawdown": 0.2,
    }
    assert gates.g1(1, good, cfg).passed
    for key, bad in [
        ("trades", 99),
        ("years", 1.5),
        ("total_return", -0.01),
        ("profit_factor", 1.1),
        ("max_drawdown", 0.3),
        ("profit_factor", None),
    ]:
        r = gates.g1(1, {**good, key: bad}, cfg)
        assert not r.passed
        assert len(r.failed()) == 1


def test_g2_checks_each_condition() -> None:
    cfg = GatesConfig()
    ok = {"total_return": 0.1}
    kw = {
        "is_sharpe": 1.0,
        "oos_sharpe": 0.6,
        "holdout": ok,
        "fees_doubled": ok,
        "by_symbol": {"BTCUSDT": ok, "ETHUSDT": ok},
        "cfg": cfg,
    }
    assert gates.g2(1, **kw).passed  # type: ignore[arg-type]
    for change, failing in [
        ({"oos_sharpe": 0.4}, "walk-forward OOS/IS Sharpe"),
        ({"is_sharpe": -0.5}, "walk-forward OOS/IS Sharpe"),
        ({"holdout": {"total_return": -0.1}}, "holdout return"),
        ({"fees_doubled": {"total_return": 0.0}}, "return with fees x2"),
        ({"by_symbol": {"BTCUSDT": ok, "ETHUSDT": {"total_return": -1}}}, "profitable symbols"),
    ]:
        r = gates.g2(1, **{**kw, **change})  # type: ignore[arg-type]
        assert [c.name for c in r.failed()] == [failing]


# ---------- registry ----------


def test_registry_versions_runs_and_stages(tmp_path: Path) -> None:
    reg = Registry(tmp_path / "r.db")
    kw = {
        "strategy": "ma_cross",
        "version": "1",
        "source_hash": "abc",
        "symbol": "BTCUSDT",
        "timeframe": "1h",
    }
    v1 = reg.get_or_create_version(params={"fast": 10, "slow": 50}, **kw)
    again = reg.get_or_create_version(params={"slow": 50, "fast": 10}, **kw)
    other = reg.get_or_create_version(params={"fast": 20, "slow": 50}, **kw)
    assert v1.id == again.id != other.id
    assert v1.stage == "backtest"

    m = market(random_walk(600))
    from incubator.evaluation.sweep import run_one

    res = run_one(MaCross, {"fast": 10, "slow": 50}, m, BacktestConfig())
    info = reg.save_run(res, v1.id, purpose="g1")
    assert info.n_trades == len(res.trades) > 0
    assert reg.get_trades(res.run_id) == res.trades
    ts, eq = reg.get_equity(res.run_id)
    assert ts == res.equity_ts and eq == pytest.approx(res.equity)
    assert reg.latest_run(v1.id, "g1") == info

    reg.set_stage(v1.id, "validation", "G1 passed")
    hist = reg.stage_history(v1.id)
    assert [(h.from_stage, h.to_stage) for h in hist] == [
        (None, "backtest"),
        ("backtest", "validation"),
    ]
    with pytest.raises(ValueError):
        reg.set_stage(v1.id, "nowhere", "x")  # type: ignore[arg-type]

    reg.set_flag("kill", "1")
    assert reg.get_flag("kill")[0] == "1"  # type: ignore[index]
    reg.clear_flag("kill")
    assert reg.get_flag("kill") is None
    reg.close()


# ---------- the promotion pipeline end to end ----------


@pytest.fixture
def evaluator(tmp_path: Path) -> Evaluator:
    store = MarketStore(tmp_path / "data")
    for i, sym in enumerate(["BTCUSDT", "ETHUSDT"]):
        df = trending(4000, seed=10 + i)
        store.append_candles(DatasetKey(category="linear", symbol=sym, timeframe=Timeframe.H1), df)
        store.save_instrument(instrument().model_copy(update={"symbol": sym}))
    cfg = AppConfig(data=DataConfig(dir=tmp_path / "data", symbols=["BTCUSDT", "ETHUSDT"]))
    cfg.evaluation.workers = 1
    cfg.evaluation.wf_folds = 3
    cfg.evaluation.wf_samples = 6
    cfg.evaluation.min_trades = 1
    return Evaluator(cfg, store, Registry(tmp_path / "registry.db"))


def test_promote_refuses_failing_gate_and_names_it(evaluator: Evaluator) -> None:
    v = evaluator.register(MaCross, {"fast": 10, "slow": 50}, "BTCUSDT", Timeframe.H1)
    out = evaluator.promote(v.id)
    assert not out.promoted
    assert out.version.stage == "backtest"
    failed = {c.name for c in out.gate.failed()}
    assert "years of data" in failed  # 4000 h of data is under two years
    stored = evaluator.registry.gate_checks(v.id)
    assert len(stored) == 1 and not stored[0].passed
    assert evaluator.registry.latest_run(v.id, "g1") is not None


def test_promote_through_the_pipeline(evaluator: Evaluator) -> None:
    g = evaluator.cfg.gates
    g.g1_min_trades, g.g1_min_years, g.g1_min_profit_factor, g.g1_max_drawdown = 1, 0, 0, 1
    g.g2_min_wf_ratio = -100
    loosen_robustness(evaluator)
    params = {"fast": 10, "slow": 50, "allow_short": False}
    v = evaluator.register(MaCross, params, "BTCUSDT", Timeframe.H1)

    out = evaluator.promote(v.id)
    assert out.promoted and out.version.stage == "validation", out.gate

    out = evaluator.promote(v.id)
    assert out.gate.gate == "G2"
    assert out.promoted and out.version.stage == "paper", out.gate.failed()
    assert "BTCUSDT" in out.deployed
    purposes = {r.purpose for r in evaluator.registry.list_runs(version_id=v.id)}
    assert {"g1", "holdout", "fees2x", "symbol:BTCUSDT", "symbol:ETHUSDT"} <= purposes
    assert {"full:BTCUSDT", "full:ETHUSDT"} <= purposes
    names = {c.name for c in out.gate.checks}
    assert {"consistent symbols", "deflated Sharpe", "Monte Carlo drawdown p95"} <= names
    assert evaluator.registry.list_walkforwards(strategy="ma_cross")

    out = evaluator.promote(v.id)  # paper -> live is disabled in v1
    assert not out.promoted and out.gate.gate == "G3" and out.version.stage == "paper"

    evaluator.retire(v.id, "test")
    with pytest.raises(ValueError, match="retired"):
        evaluator.promote(v.id)


def test_holdout_is_never_seen_by_tuning(evaluator: Evaluator) -> None:
    tune, full = evaluator.tuning("BTCUSDT", Timeframe.H1)
    assert len(tune) == holdout_index(len(full), 0.2)
    sets = evaluator.param_sets(MaCross, method="random", samples=3)
    info, _ = evaluator.sweep(MaCross, "BTCUSDT", Timeframe.H1, sets, method="random")
    assert info.end_ts == tune.end_ts < full.end_ts


def test_changed_code_is_refused(evaluator: Evaluator) -> None:
    v = evaluator.registry.get_or_create_version(
        strategy="ma_cross",
        version="1",
        source_hash="0" * 12,
        params={},
        symbol="BTCUSDT",
        timeframe="1h",
    )
    with pytest.raises(RuntimeError, match="code changed"):
        evaluator.promote(v.id)


# ---------- robustness (consistency, deflated Sharpe, neighbours, Monte Carlo) ----------


def loosen_robustness(evaluator: Evaluator) -> None:
    """The fixture has ~5.5 months of data: two quarters. Thresholds that let it pass."""
    g = evaluator.cfg.gates
    g.g2_min_profitable_quarters, g.g2_max_quarter_profit_share, g.g2_worst_quarter = 0, 100, -1
    g.g2_min_regime_return, g.g2_min_deflated_sharpe = -1, 0
    g.g2_min_neighbours_profitable, g.g2_min_neighbour_ratio, g.g2_max_mc_drawdown = 0, -100, 1
    g.g2_max_calendar_month_share, g.g2_min_profitable_calendar_months = 100, 0
    evaluator.cfg.evaluation.objective = "sharpe"


def test_robustness_report_checks_and_storage(evaluator: Evaluator) -> None:
    v = evaluator.register(MaCross, {"fast": 10, "slow": 50}, "BTCUSDT", Timeframe.H1)
    rep = evaluator.robustness(v)
    names = {c.name for c in rep.checks}
    assert {
        "consistent symbols",
        "deflated Sharpe",
        "neighbours profitable",
        "neighbour objective ratio",
        "Monte Carlo drawdown p95",
    } <= names
    assert set(rep.scorecards) == {"BTCUSDT", "ETHUSDT"}
    assert rep.trials == 1 and rep.neighbours
    assert 0 <= rep.mc_drawdown_median <= rep.mc_drawdown_p95
    stored = evaluator.registry.latest_robustness(v.id)
    assert stored is not None and RobustnessReport.model_validate(stored) == rep


def test_robustness_counts_sweep_trials(evaluator: Evaluator) -> None:
    sets = [{"fast": 10, "slow": 50}, {"fast": 15, "slow": 60}, {"fast": 20, "slow": 40}]
    evaluator.sweep(MaCross, "BTCUSDT", Timeframe.H1, sets, method="grid")
    v = evaluator.register(MaCross, sets[0], "BTCUSDT", Timeframe.H1)
    assert evaluator.robustness(v).trials == 3


def test_g2_includes_robustness_checks(evaluator: Evaluator) -> None:
    v = evaluator.register(MaCross, {"fast": 10, "slow": 50}, "BTCUSDT", Timeframe.H1)
    res = evaluator.evaluate_g2(v)
    names = {c.name for c in res.checks}
    assert {"walk-forward OOS/IS Sharpe", "consistent symbols", "deflated Sharpe"} <= names
    assert any(n.startswith("BTCUSDT profitable quarters") for n in names)


def test_consistent_symbols_requires_own_symbol() -> None:
    assert not symbols_check("BTCUSDT", ["ETHUSDT", "SOLUSDT"], 2).passed
    assert not symbols_check("BTCUSDT", ["BTCUSDT"], 2).passed
    assert symbols_check("BTCUSDT", ["BTCUSDT", "SOLUSDT"], 2).passed


def test_promote_to_paper_deploys_passing_free_symbols_and_skips_taken(
    evaluator: Evaluator, monkeypatch: pytest.MonkeyPatch
) -> None:
    reg = evaluator.registry
    store = PaperStore(reg)
    other = evaluator.register(MaCross, {"fast": 20, "slow": 60}, "ETHUSDT", Timeframe.H1)
    reg.set_stage(other.id, "paper", "test")
    taken = store.create_deployment(other.id, "ETHUSDT")
    v = evaluator.register(MaCross, {"fast": 10, "slow": 50}, "BTCUSDT", Timeframe.H1)
    reg.set_stage(v.id, "validation", "test")

    def fake_g2(version: object, on_progress: object = None) -> GateResult:
        reg.save_robustness(v.id, {"passing_symbols": ["ETHUSDT", "BTCUSDT", "SOLUSDT"]})
        return GateResult(
            version_id=v.id,
            gate="G2",
            passed=True,
            checks=[GateCheck(name="fake", passed=True, value=1, threshold=1)],
        )

    monkeypatch.setattr(evaluator, "evaluate_g2", fake_g2)
    out = evaluator.promote(v.id)
    assert out.promoted and out.version.stage == "paper"
    assert out.deployed == ["BTCUSDT", "SOLUSDT"]  # own symbol first, then the report's order
    assert set(out.skipped) == {"ETHUSDT"} and f"#{taken.id}" in out.skipped["ETHUSDT"]
    mine = [d for d in store.list_deployments() if d.version_id == v.id]
    assert sorted(d.symbol for d in mine) == ["BTCUSDT", "SOLUSDT"]
