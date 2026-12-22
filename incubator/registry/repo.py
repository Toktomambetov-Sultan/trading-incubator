"""Registry access: the one place that reads and writes the registry tables.

Methods return plain Pydantic objects, so the CLI, the API server and the
paper runner can use them without touching SQLAlchemy sessions.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy import delete, func, insert, select
from sqlalchemy.orm import Session, sessionmaker

from incubator.core.models import RunResult, Trade
from incubator.registry.db import (
    AlertRow,
    ControlRow,
    EquityRow,
    GateCheckRow,
    RobustnessRow,
    RunRow,
    StageHistoryRow,
    StrategyRow,
    SweepPointRow,
    SweepRow,
    TradeRow,
    VersionRow,
    WalkForwardRow,
    make_engine,
)
from incubator.registry.db import RegistrySchemaError as RegistrySchemaError  # re-export

Stage = Literal["backtest", "validation", "paper", "live", "retired"]
STAGES: tuple[Stage, ...] = ("backtest", "validation", "paper", "live", "retired")


def now_ms() -> int:
    return int(time.time() * 1000)


def params_hash(params: dict[str, Any]) -> str:
    raw = json.dumps(params, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:12]


class VersionInfo(BaseModel):
    id: int
    strategy: str
    version: str
    source_hash: str
    params_hash: str
    params: dict[str, Any]
    symbol: str
    timeframe: str
    stage: Stage
    created_ts: int
    updated_ts: int

    @property
    def label(self) -> str:
        return f"#{self.id} {self.strategy} v{self.version} [{self.source_hash}/{self.params_hash}]"


class RunInfo(BaseModel):
    id: str
    version_id: int
    kind: str
    purpose: str
    symbol: str
    timeframe: str
    start_ts: int
    end_ts: int
    config: dict[str, Any]
    metrics: dict[str, Any]
    n_trades: int
    n_rejected: int
    status: str
    created_ts: int


class SweepInfo(BaseModel):
    id: int
    strategy: str
    version: str
    source_hash: str
    symbol: str
    timeframe: str
    start_ts: int
    end_ts: int
    method: str
    objective: str
    config: dict[str, Any]
    n_points: int
    seconds: float
    created_ts: int


class SweepPoint(BaseModel):
    params: dict[str, Any]
    metrics: dict[str, Any]
    error: str | None = None


class WalkForwardInfo(BaseModel):
    id: int
    strategy: str
    version: str
    source_hash: str
    symbol: str
    timeframe: str
    start_ts: int
    end_ts: int
    config: dict[str, Any]
    folds: list[dict[str, Any]]
    is_sharpe: float | None
    oos_sharpe: float | None
    oos_return: float | None
    created_ts: int


class GateCheck(BaseModel):
    """One condition of a gate."""

    name: str
    passed: bool
    value: Any = None
    threshold: Any = None
    detail: str = ""


class GateResult(BaseModel):
    id: int | None = None
    version_id: int
    gate: str
    passed: bool
    checks: list[GateCheck]
    created_ts: int = 0

    def failed(self) -> list[GateCheck]:
        return [c for c in self.checks if not c.passed]


class StageChange(BaseModel):
    version_id: int
    from_stage: str | None
    to_stage: str
    reason: str
    ts: int


class Alert(BaseModel):
    id: int
    ts: int
    level: str
    source: str
    message: str
    version_id: int | None = None


def _version(r: VersionRow) -> VersionInfo:
    return VersionInfo.model_validate(r, from_attributes=True)


def _run(r: RunRow) -> RunInfo:
    return RunInfo.model_validate(r, from_attributes=True)


class Registry:
    def __init__(self, path: Path | str) -> None:
        self.path = path
        self.engine = make_engine(path)
        self._sessions = sessionmaker(self.engine, expire_on_commit=False)

    @contextmanager
    def session(self) -> Iterator[Session]:
        with self._sessions() as s, s.begin():
            yield s

    def close(self) -> None:
        self.engine.dispose()

    # ---------- versions (candidates) ----------

    def get_or_create_version(
        self,
        *,
        strategy: str,
        version: str,
        source_hash: str,
        params: dict[str, Any],
        symbol: str,
        timeframe: str,
    ) -> VersionInfo:
        ph = params_hash(params)
        with self.session() as s:
            row = s.scalar(
                select(VersionRow).where(
                    VersionRow.strategy == strategy,
                    VersionRow.version == version,
                    VersionRow.source_hash == source_hash,
                    VersionRow.params_hash == ph,
                )
            )
            if row is not None:
                return _version(row)
            t = now_ms()
            if s.get(StrategyRow, strategy) is None:
                s.add(StrategyRow(name=strategy, created_ts=t))
            row = VersionRow(
                strategy=strategy,
                version=version,
                source_hash=source_hash,
                params_hash=ph,
                params=params,
                symbol=symbol,
                timeframe=timeframe,
                stage="backtest",
                created_ts=t,
                updated_ts=t,
            )
            s.add(row)
            s.flush()
            s.add(
                StageHistoryRow(
                    version_id=row.id,
                    from_stage=None,
                    to_stage="backtest",
                    reason="registered",
                    ts=t,
                )
            )
            return _version(row)

    def get_version(self, version_id: int) -> VersionInfo | None:
        with self.session() as s:
            row = s.get(VersionRow, version_id)
            return _version(row) if row else None

    def list_versions(
        self, *, strategy: str | None = None, stage: str | None = None
    ) -> list[VersionInfo]:
        q = select(VersionRow).order_by(VersionRow.id)
        if strategy:
            q = q.where(VersionRow.strategy == strategy)
        if stage:
            q = q.where(VersionRow.stage == stage)
        with self.session() as s:
            return [_version(r) for r in s.scalars(q)]

    def set_stage(self, version_id: int, to_stage: Stage, reason: str) -> VersionInfo:
        if to_stage not in STAGES:
            raise ValueError(f"unknown stage {to_stage!r}")
        with self.session() as s:
            row = s.get(VersionRow, version_id)
            if row is None:
                raise KeyError(f"no version #{version_id}")
            t = now_ms()
            s.add(
                StageHistoryRow(
                    version_id=version_id,
                    from_stage=row.stage,
                    to_stage=to_stage,
                    reason=reason,
                    ts=t,
                )
            )
            row.stage = to_stage
            row.updated_ts = t
            s.flush()
            return _version(row)

    def stage_history(self, version_id: int) -> list[StageChange]:
        with self.session() as s:
            rows = s.scalars(
                select(StageHistoryRow)
                .where(StageHistoryRow.version_id == version_id)
                .order_by(StageHistoryRow.id)
            )
            return [StageChange.model_validate(r, from_attributes=True) for r in rows]

    # ---------- runs ----------

    def save_run(
        self,
        result: RunResult,
        version_id: int,
        *,
        purpose: str = "manual",
        status: str = "finished",
        equity: bool = True,
    ) -> RunInfo:
        with self.session() as s:
            row = RunRow(
                id=result.run_id,
                version_id=version_id,
                kind=result.kind,
                purpose=purpose,
                symbol=result.symbol,
                timeframe=result.timeframe.value,
                start_ts=result.start_ts,
                end_ts=result.end_ts,
                config=result.config,
                metrics=result.metrics,
                n_trades=len(result.trades),
                n_rejected=len(result.rejected_orders),
                status=status,
                created_ts=now_ms(),
            )
            s.add(row)
            s.flush()
            self._insert_trades(s, result.run_id, result.trades)
            if equity and result.equity:
                s.execute(
                    insert(EquityRow),
                    [
                        {"run_id": result.run_id, "ts": t, "equity": e}
                        for t, e in zip(result.equity_ts, result.equity, strict=True)
                    ],
                )
            return _run(row)

    @staticmethod
    def _insert_trades(s: Session, run_id: str, trades: Sequence[Trade]) -> None:
        if trades:
            s.execute(insert(TradeRow), [{"run_id": run_id, **t.model_dump()} for t in trades])

    def get_run(self, run_id: str) -> RunInfo | None:
        with self.session() as s:
            row = s.get(RunRow, run_id)
            return _run(row) if row else None

    def list_runs(
        self,
        *,
        version_id: int | None = None,
        kind: str | None = None,
        purpose: str | None = None,
        limit: int | None = None,
    ) -> list[RunInfo]:
        q = select(RunRow).order_by(RunRow.created_ts.desc(), RunRow.id)
        if version_id is not None:
            q = q.where(RunRow.version_id == version_id)
        if kind:
            q = q.where(RunRow.kind == kind)
        if purpose:
            q = q.where(RunRow.purpose == purpose)
        if limit:
            q = q.limit(limit)
        with self.session() as s:
            return [_run(r) for r in s.scalars(q)]

    def latest_run(self, version_id: int, purpose: str) -> RunInfo | None:
        runs = self.list_runs(version_id=version_id, purpose=purpose, limit=1)
        return runs[0] if runs else None

    def get_trades(self, run_id: str) -> list[Trade]:
        with self.session() as s:
            rows = s.scalars(
                select(TradeRow).where(TradeRow.run_id == run_id).order_by(TradeRow.id)
            )
            return [Trade.model_validate(r, from_attributes=True) for r in rows]

    def get_equity(self, run_id: str) -> tuple[list[int], list[float]]:
        with self.session() as s:
            rows = s.execute(
                select(EquityRow.ts, EquityRow.equity)
                .where(EquityRow.run_id == run_id)
                .order_by(EquityRow.ts)
            ).all()
        return [r[0] for r in rows], [r[1] for r in rows]

    def delete_run(self, run_id: str) -> None:
        with self.session() as s:
            s.execute(delete(TradeRow).where(TradeRow.run_id == run_id))
            s.execute(delete(EquityRow).where(EquityRow.run_id == run_id))
            s.execute(delete(RunRow).where(RunRow.id == run_id))

    # paper runs grow while they run

    def append_paper(
        self,
        run_id: str,
        *,
        trades: Sequence[Trade] = (),
        equity: Sequence[tuple[int, float]] = (),
        metrics: dict[str, Any] | None = None,
        end_ts: int | None = None,
        status: str | None = None,
        session: Session | None = None,
    ) -> None:
        """Add to a paper run. Pass `session` to make it part of a larger transaction."""
        if session is None:
            with self.session() as s:
                self.append_paper(
                    run_id,
                    trades=trades,
                    equity=equity,
                    metrics=metrics,
                    end_ts=end_ts,
                    status=status,
                    session=s,
                )
            return
        s = session
        row = s.get(RunRow, run_id)
        if row is None:
            raise KeyError(f"no run {run_id}")
        self._insert_trades(s, run_id, trades)
        row.n_trades += len(trades)
        for ts, eq in equity:
            s.merge(EquityRow(run_id=run_id, ts=ts, equity=eq))
        if metrics is not None:
            row.metrics = metrics
        if end_ts is not None:
            row.end_ts = end_ts
        if status is not None:
            row.status = status

    # ---------- sweeps ----------

    def save_sweep(self, info: dict[str, Any], points: Sequence[SweepPoint]) -> SweepInfo:
        with self.session() as s:
            row = SweepRow(**info, n_points=len(points), created_ts=now_ms())
            s.add(row)
            s.flush()
            if points:
                s.execute(
                    insert(SweepPointRow),
                    [{"sweep_id": row.id, **p.model_dump()} for p in points],
                )
            return SweepInfo.model_validate(row, from_attributes=True)

    def sweep_sharpes(self, strategy: str, symbol: str, timeframe: str) -> list[float]:
        """Annualised Sharpe of every sweep point tried for this strategy on this
        symbol and timeframe (the trials for the deflated Sharpe ratio)."""
        q = (
            select(SweepPointRow.metrics)
            .join(SweepRow, SweepPointRow.sweep_id == SweepRow.id)
            .where(
                SweepRow.strategy == strategy,
                SweepRow.symbol == symbol,
                SweepRow.timeframe == timeframe,
                SweepPointRow.error.is_(None),
            )
        )
        with self.session() as s:
            vals = [m.get("sharpe") for m in s.scalars(q)]
        return [float(v) for v in vals if v is not None]

    def list_sweeps(self, *, strategy: str | None = None) -> list[SweepInfo]:
        q = select(SweepRow).order_by(SweepRow.id.desc())
        if strategy:
            q = q.where(SweepRow.strategy == strategy)
        with self.session() as s:
            return [SweepInfo.model_validate(r, from_attributes=True) for r in s.scalars(q)]

    def get_sweep(self, sweep_id: int) -> tuple[SweepInfo, list[SweepPoint]] | None:
        with self.session() as s:
            row = s.get(SweepRow, sweep_id)
            if row is None:
                return None
            pts = s.scalars(
                select(SweepPointRow)
                .where(SweepPointRow.sweep_id == sweep_id)
                .order_by(SweepPointRow.id)
            )
            return (
                SweepInfo.model_validate(row, from_attributes=True),
                [SweepPoint.model_validate(p, from_attributes=True) for p in pts],
            )

    # ---------- walk-forward ----------

    def save_walkforward(self, info: dict[str, Any]) -> WalkForwardInfo:
        with self.session() as s:
            row = WalkForwardRow(**info, created_ts=now_ms())
            s.add(row)
            s.flush()
            return WalkForwardInfo.model_validate(row, from_attributes=True)

    def list_walkforwards(self, *, strategy: str | None = None) -> list[WalkForwardInfo]:
        q = select(WalkForwardRow).order_by(WalkForwardRow.id.desc())
        if strategy:
            q = q.where(WalkForwardRow.strategy == strategy)
        with self.session() as s:
            return [WalkForwardInfo.model_validate(r, from_attributes=True) for r in s.scalars(q)]

    def latest_walkforward(
        self, *, strategy: str, version: str, source_hash: str, symbol: str, timeframe: str
    ) -> WalkForwardInfo | None:
        with self.session() as s:
            row = s.scalar(
                select(WalkForwardRow)
                .where(
                    WalkForwardRow.strategy == strategy,
                    WalkForwardRow.version == version,
                    WalkForwardRow.source_hash == source_hash,
                    WalkForwardRow.symbol == symbol,
                    WalkForwardRow.timeframe == timeframe,
                )
                .order_by(WalkForwardRow.id.desc())
                .limit(1)
            )
            return WalkForwardInfo.model_validate(row, from_attributes=True) if row else None

    # ---------- gates ----------

    def record_gate(self, result: GateResult) -> GateResult:
        with self.session() as s:
            row = GateCheckRow(
                version_id=result.version_id,
                gate=result.gate,
                passed=result.passed,
                checks=[c.model_dump(mode="json") for c in result.checks],
                created_ts=now_ms(),
            )
            s.add(row)
            s.flush()
            return result.model_copy(update={"id": row.id, "created_ts": row.created_ts})

    def gate_checks(self, version_id: int) -> list[GateResult]:
        with self.session() as s:
            rows = s.scalars(
                select(GateCheckRow)
                .where(GateCheckRow.version_id == version_id)
                .order_by(GateCheckRow.id)
            )
            return [GateResult.model_validate(r, from_attributes=True) for r in rows]

    # ---------- alerts ----------

    def save_robustness(self, version_id: int, report: dict[str, Any]) -> None:
        with self.session() as s:
            s.add(RobustnessRow(version_id=version_id, created_ts=now_ms(), report=report))

    def latest_robustness(self, version_id: int) -> dict[str, Any] | None:
        q = (
            select(RobustnessRow.report)
            .where(RobustnessRow.version_id == version_id)
            .order_by(RobustnessRow.id.desc())
            .limit(1)
        )
        with self.session() as s:
            return s.scalars(q).first()

    def add_alert(
        self, level: str, source: str, message: str, version_id: int | None = None
    ) -> Alert:
        with self.session() as s:
            row = AlertRow(
                ts=now_ms(), level=level, source=source, message=message, version_id=version_id
            )
            s.add(row)
            s.flush()
            return Alert.model_validate(row, from_attributes=True)

    def list_alerts(self, limit: int = 100) -> list[Alert]:
        with self.session() as s:
            rows = s.scalars(select(AlertRow).order_by(AlertRow.id.desc()).limit(limit))
            return [Alert.model_validate(r, from_attributes=True) for r in rows]

    # ---------- control flags ----------

    def set_flag(self, key: str, value: str) -> None:
        with self.session() as s:
            s.merge(ControlRow(key=key, value=value, ts=now_ms()))

    def get_flag(self, key: str) -> tuple[str, int] | None:
        with self.session() as s:
            row = s.get(ControlRow, key)
            return (row.value, row.ts) if row else None

    def clear_flag(self, key: str) -> None:
        with self.session() as s:
            s.execute(delete(ControlRow).where(ControlRow.key == key))

    # ---------- summary ----------

    def counts(self) -> dict[str, int]:
        with self.session() as s:
            return {
                "versions": s.scalar(select(func.count()).select_from(VersionRow)) or 0,
                "runs": s.scalar(select(func.count()).select_from(RunRow)) or 0,
                "sweeps": s.scalar(select(func.count()).select_from(SweepRow)) or 0,
            }
