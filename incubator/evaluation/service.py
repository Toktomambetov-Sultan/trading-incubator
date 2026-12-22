"""Evaluation service: backtests, sweeps, walk-forward and promotion, wired to
the market store and the registry. The CLI and the API server both call this.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from incubator.backtest.config import BacktestConfig
from incubator.core.config import AppConfig
from incubator.core.models import RunResult
from incubator.core.timeframes import Timeframe
from incubator.data.store import MarketStore
from incubator.evaluation import gates
from incubator.evaluation.consistency import Scorecard, scorecard
from incubator.evaluation.dsr import deflated_sharpe
from incubator.evaluation.market import (
    Market,
    MissingDataError,
    load_market,
    split_holdout,
    with_warmup,
)
from incubator.evaluation.metrics import YEAR_MS
from incubator.evaluation.robustness import (
    NeighbourResult,
    RobustnessReport,
    changed_label,
    mc_drawdowns,
    neighbours,
    return_moments,
    robustness_checks,
    trade_returns,
)
from incubator.evaluation.sweep import (
    Dim,
    StrategyClass,
    SweepRunner,
    Task,
    grid,
    param_space,
    parse_range,
    random_sets,
    run_one,
    run_sweep,
)
from incubator.evaluation.walkforward import walk_forward
from incubator.paper.store import PaperStore
from incubator.registry.repo import (
    GateResult,
    Registry,
    RunInfo,
    SweepInfo,
    SweepPoint,
    VersionInfo,
    WalkForwardInfo,
    now_ms,
)
from incubator.sdk.discovery import get_strategy

Progress = Callable[[str], None]


@dataclass
class PromoteOutcome:
    version: VersionInfo
    gate: GateResult
    promoted: bool
    deployed: list[str] = field(default_factory=list)  # symbols newly deployed in paper
    skipped: dict[str, str] = field(default_factory=dict)  # symbol -> why it was not


class Evaluator:
    def __init__(self, cfg: AppConfig, store: MarketStore, registry: Registry) -> None:
        self.cfg = cfg
        self.store = store
        self.registry = registry

    # ---------- data ----------

    def market(
        self, symbol: str, tf: Timeframe, start: int | None = None, end: int | None = None
    ) -> Market:
        return load_market(self.store, self.cfg.data.category, symbol.upper(), tf, start, end)

    def tuning(self, symbol: str, tf: Timeframe) -> tuple[Market, Market]:
        """(tuning period, full data)."""
        full = self.market(symbol, tf)
        tune, _ = split_holdout(full, self.cfg.evaluation.holdout_fraction)
        return tune, full

    # ---------- versions ----------

    def register(
        self, cls: StrategyClass, params: Mapping[str, Any], symbol: str, tf: Timeframe
    ) -> VersionInfo:
        strat = cls(dict(params))
        d = strat.describe()
        return self.registry.get_or_create_version(
            strategy=d["name"],
            version=d["version"],
            source_hash=d["source_hash"],
            params=d["params"],
            symbol=symbol.upper(),
            timeframe=tf.value,
        )

    def strategy_class(self, v: VersionInfo) -> StrategyClass:
        cls = get_strategy(v.strategy)
        if cls.version != v.version or cls.source_hash() != v.source_hash:
            raise RuntimeError(
                f"{v.label}: the code changed since this version was registered "
                f"(now v{cls.version} [{cls.source_hash()}]); register the new version instead"
            )
        return cls

    # ---------- backtests ----------

    def backtest(
        self,
        cls: StrategyClass,
        params: Mapping[str, Any],
        market: Market,
        bt: BacktestConfig | None = None,
        *,
        purpose: str = "manual",
        save: bool = True,
        version: VersionInfo | None = None,
    ) -> tuple[RunResult, RunInfo | None]:
        res = run_one(cls, params, market, bt or BacktestConfig())
        if not save:
            return res, None
        v = version or self.register(cls, params, market.symbol, market.timeframe)
        return res, self.registry.save_run(res, v.id, purpose=purpose)

    # ---------- sweeps ----------

    def sweep_dims(self, cls: StrategyClass, ranges: Sequence[str] = ()) -> list[Dim]:
        dims = param_space(cls)
        if not ranges:
            return list(dims.values())
        return [parse_range(r, dims) for r in ranges]

    def param_sets(
        self,
        cls: StrategyClass,
        *,
        method: str,
        ranges: Sequence[str] = (),
        fixed: Mapping[str, Any] | None = None,
        points: int = 3,
        samples: int = 100,
        seed: int | None = None,
    ) -> list[dict[str, Any]]:
        dims = self.sweep_dims(cls, ranges)
        fixed = dict(fixed or {})
        dims = [d for d in dims if d.name not in fixed]
        if method == "grid":
            return grid(dims, points, fixed)
        if method == "random":
            return random_sets(
                dims, samples, self.cfg.evaluation.seed if seed is None else seed, fixed
            )
        raise ValueError(f"unknown sweep method {method!r} (grid or random)")

    def sweep(
        self,
        cls: StrategyClass,
        symbol: str,
        tf: Timeframe,
        param_sets: Sequence[Mapping[str, Any]],
        *,
        method: str,
        bt: BacktestConfig | None = None,
        workers: int | None = None,
        on_done: Callable[[int, int], None] | None = None,
    ) -> tuple[SweepInfo, list[SweepPoint]]:
        """Run every parameter set on the tuning period (holdout excluded) and store it."""
        tune, _ = self.tuning(symbol, tf)
        bt = bt or BacktestConfig()
        workers = workers or self.cfg.evaluation.workers
        t0 = time.perf_counter()
        points = run_sweep(cls, param_sets, tune, bt, workers=workers, on_done=on_done)
        info = self.registry.save_sweep(
            {
                "strategy": cls.name,
                "version": cls.version,
                "source_hash": cls.source_hash(),
                "symbol": tune.symbol,
                "timeframe": tf.value,
                "start_ts": tune.start_ts,
                "end_ts": tune.end_ts,
                "method": method,
                "objective": self.cfg.evaluation.objective,
                "config": bt.model_dump(),
                "seconds": round(time.perf_counter() - t0, 2),
            },
            points,
        )
        return info, points

    # ---------- walk-forward ----------

    def walkforward(
        self,
        cls: StrategyClass,
        symbol: str,
        tf: Timeframe,
        *,
        param_sets: Sequence[Mapping[str, Any]] | None = None,
        bt: BacktestConfig | None = None,
        workers: int | None = None,
        on_progress: Progress | None = None,
    ) -> WalkForwardInfo:
        ev = self.cfg.evaluation
        tune, _ = self.tuning(symbol, tf)
        if param_sets is None:
            param_sets = self.param_sets(cls, method="random", samples=ev.wf_samples)
        bt = bt or BacktestConfig()
        out = walk_forward(
            cls,
            tune,
            bt,
            param_sets,
            folds=ev.wf_folds,
            train_ratio=ev.wf_train_ratio,
            objective=ev.objective,
            min_trades=ev.min_trades,
            workers=workers or ev.workers,
            on_progress=on_progress,
        )
        return self.registry.save_walkforward(
            {
                "strategy": cls.name,
                "version": cls.version,
                "source_hash": cls.source_hash(),
                "symbol": tune.symbol,
                "timeframe": tf.value,
                "start_ts": tune.start_ts,
                "end_ts": tune.end_ts,
                "config": {
                    "folds": ev.wf_folds,
                    "train_ratio": ev.wf_train_ratio,
                    "objective": ev.objective,
                    "min_trades": ev.min_trades,
                    "param_sets": len(param_sets),
                    "backtest": bt.model_dump(),
                    "oos_equity_ts": out.oos_equity_ts,
                    "oos_equity": out.oos_equity,
                },
                "folds": [f.to_dict() for f in out.folds],
                "is_sharpe": out.is_sharpe,
                "oos_sharpe": out.oos_sharpe,
                "oos_return": out.oos_return,
            }
        )

    # ---------- promotion ----------

    def evaluate_g1(self, v: VersionInfo) -> GateResult:
        cls = self.strategy_class(v)
        tune, _ = self.tuning(v.symbol, Timeframe.parse(v.timeframe))
        res, _ = self.backtest(cls, v.params, tune, purpose="g1", version=v)
        return gates.g1(v.id, res.metrics, self.cfg.gates)

    def robustness(self, v: VersionInfo, on_progress: Progress | None = None) -> RobustnessReport:
        """Consistency scorecards on every G2 symbol (whole history, fixed params),
        then deflated Sharpe, parameter neighbours and Monte Carlo drawdown on the
        version's own symbol (tuning period). Stored in the registry."""
        cls = self.strategy_class(v)
        tf = Timeframe.parse(v.timeframe)
        g = self.cfg.gates
        say = on_progress or (lambda _m: None)
        bt = BacktestConfig()
        symbols = list(dict.fromkeys([v.symbol, *(g.g2_symbols or self.cfg.data.symbols)]))

        cards: dict[str, Scorecard] = {}
        for sym in symbols:
            try:
                full = self.market(sym, tf)
            except MissingDataError as e:
                say(f"{sym}: no data ({e}); counted as not consistent")
                continue
            say(f"{sym}: whole-history backtest for the consistency scorecard")
            res, _ = self.backtest(cls, v.params, full, bt, purpose=f"full:{sym}", version=v)
            _, hold = split_holdout(full, self.cfg.evaluation.holdout_fraction)
            cards[sym] = scorecard(
                sym,
                np.asarray(res.equity_ts, dtype="int64"),
                np.asarray(res.equity, dtype="float64"),
                bt.initial_capital,
                full.data,
                hold.start_ts if len(hold) else full.end_ts + 1,
                g,
            )
        passing = [s for s, c in cards.items() if c.passed]

        tune, _ = self.tuning(v.symbol, tf)
        say("tuning-period backtest for deflated Sharpe and Monte Carlo")
        base = run_one(cls, v.params, tune, bt)
        sr, n_obs, skew, kurt = return_moments(base.equity, bt.initial_capital)
        per_year = YEAR_MS / tf.ms
        trials = self.registry.sweep_sharpes(v.strategy, v.symbol, v.timeframe)
        n_trials = max(1, len(trials))
        var = float(np.var(trials, ddof=1)) / per_year if len(trials) > 1 else 0.0
        dsr = deflated_sharpe(sr, n_obs, skew, kurt, n_trials, var)

        objective = self.cfg.evaluation.objective
        chosen = base.metrics.get(objective)
        variants = neighbours(v.params, param_space(cls))
        say(f"{len(variants)} neighbouring parameter sets")
        with SweepRunner(cls, tune, bt, self.cfg.evaluation.workers) as runner:
            results = runner.run([Task(params=p) for p in variants])
        neigh = [
            NeighbourResult(
                params=p,
                changed=changed_label(v.params, p),
                total_return=r.point.metrics.get("total_return"),
                objective=r.point.metrics.get(objective),
            )
            for p, r in zip(variants, results, strict=True)
        ]
        rets = trade_returns(base.trades, base.equity_ts, base.equity, bt.initial_capital)
        mc_med, mc_p95 = mc_drawdowns(rets, g.g2_mc_samples, self.cfg.evaluation.seed)

        checks = robustness_checks(
            v.symbol,
            passing,
            dsr,
            neigh,
            None if chosen is None else float(chosen),
            mc_p95,
            g,
        )
        consistency_checks = cards[v.symbol].checks if v.symbol in cards else []
        report = RobustnessReport(
            version_id=v.id,
            created_ts=now_ms(),
            scorecards=cards,
            deflated_sharpe=dsr,
            trials=n_trials,
            neighbours=neigh,
            chosen_objective=None if chosen is None else float(chosen),
            mc_drawdown_median=mc_med,
            mc_drawdown_p95=mc_p95,
            checks=[
                *checks,
                *(
                    c.model_copy(update={"name": f"{v.symbol} {c.name}"})
                    for c in consistency_checks
                ),
            ],
            passed=all(c.passed for c in checks),
            passing_symbols=passing,
        )
        self.registry.save_robustness(v.id, report.model_dump(mode="json"))
        return report

    def evaluate_g2(self, v: VersionInfo, on_progress: Progress | None = None) -> GateResult:
        cls = self.strategy_class(v)
        tf = Timeframe.parse(v.timeframe)
        say = on_progress or (lambda _m: None)

        wf = self.registry.latest_walkforward(
            strategy=v.strategy,
            version=v.version,
            source_hash=v.source_hash,
            symbol=v.symbol,
            timeframe=v.timeframe,
        )
        if wf is None:
            say("no walk-forward stored for this version; running one")
            wf = self.walkforward(cls, v.symbol, tf, on_progress=say)

        full = self.market(v.symbol, tf)
        tune, hold = split_holdout(full, self.cfg.evaluation.holdout_fraction)
        if len(hold) == 0:
            raise ValueError("holdout_fraction is 0: there is no holdout period to check")
        warm = cls(v.params).warmup_bars
        hold_m, _ = with_warmup(full, len(tune), len(full), warm)
        say("holdout backtest")
        holdout, _ = self.backtest(cls, v.params, hold_m, purpose="holdout", version=v)

        say(f"fees x{self.cfg.gates.g2_fee_multiplier:g} backtest")
        fees2, _ = self.backtest(
            cls,
            v.params,
            tune,
            BacktestConfig(fee_multiplier=self.cfg.gates.g2_fee_multiplier),
            purpose="fees2x",
            version=v,
        )
        by_symbol: dict[str, dict[str, Any]] = {}
        for sym in self.cfg.gates.g2_symbols or self.cfg.data.symbols:
            say(f"{sym} backtest")
            sym_tune, _ = self.tuning(sym, tf)
            r, _ = self.backtest(cls, v.params, sym_tune, purpose=f"symbol:{sym}", version=v)
            by_symbol[sym] = r.metrics
        return gates.g2(
            v.id,
            is_sharpe=wf.is_sharpe,
            oos_sharpe=wf.oos_sharpe,
            holdout=holdout.metrics,
            fees_doubled=fees2.metrics,
            by_symbol=by_symbol,
            cfg=self.cfg.gates,
            extra_checks=self.robustness(v, say).checks,
        )

    def promote(self, version_id: int, on_progress: Progress | None = None) -> PromoteOutcome:
        v = self.registry.get_version(version_id)
        if v is None:
            raise KeyError(f"no version #{version_id}")
        if v.stage == "retired":
            raise ValueError(f"{v.label} is retired; retired versions cannot be promoted")
        if v.stage == "live":
            raise ValueError(f"{v.label} is already at the last stage")
        if v.stage == "backtest":
            result = self.evaluate_g1(v)
        elif v.stage == "validation":
            result = self.evaluate_g2(v, on_progress)
        else:
            result = gates.g3_disabled(v.id)
        result = self.registry.record_gate(result)
        if not result.passed:
            return PromoteOutcome(v, result, False)
        to = gates.NEXT_STAGE[v.stage]
        v = self.registry.set_stage(v.id, to, f"{result.gate} passed")  # type: ignore[arg-type]
        out = PromoteOutcome(v, result, True)
        if to == "paper":
            self._deploy(v, out)
        return out

    def _deploy(self, v: VersionInfo, out: PromoteOutcome) -> None:
        """Deploy a version that reached paper on its own symbol and on every other
        symbol its robustness report passed, skipping symbols already traded."""
        report = self.registry.latest_robustness(v.id) or {}
        symbols = [v.symbol] + [s for s in report.get("passing_symbols", []) if s != v.symbol]
        store = PaperStore(self.registry)
        for sym in symbols:
            try:
                store.create_deployment(v.id, sym)
            except ValueError as e:
                out.skipped[sym] = str(e)
            else:
                out.deployed.append(sym)

    def retire(self, version_id: int, reason: str) -> VersionInfo:
        v = self.registry.get_version(version_id)
        if v is None:
            raise KeyError(f"no version #{version_id}")
        if v.stage == "retired":
            return v
        return self.registry.set_stage(version_id, "retired", reason)
