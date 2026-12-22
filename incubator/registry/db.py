"""Registry database schema (SQLite via SQLAlchemy 2).

A *candidate* ("version" in the tables) is one strategy version run with one
parameter set: name + version + SHA of the source file + hash of the params.
Results therefore always map to exact code and exact parameters.

The same database holds the paper-trading state (see paper/), so the
dashboard, CLI and runner share one file. WAL mode lets them read and write
at the same time.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, ClassVar

from sqlalchemy import (
    JSON,
    Boolean,
    Engine,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    event,
    inspect,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.pool import StaticPool


class Base(DeclarativeBase):
    type_annotation_map: ClassVar[dict[Any, Any]] = {dict[str, Any]: JSON, list[Any]: JSON}


class StrategyRow(Base):
    __tablename__ = "strategies"

    name: Mapped[str] = mapped_column(String(100), primary_key=True)
    created_ts: Mapped[int] = mapped_column(Integer)


class VersionRow(Base):
    __tablename__ = "versions"
    __table_args__ = (UniqueConstraint("strategy", "version", "source_hash", "params_hash"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    strategy: Mapped[str] = mapped_column(ForeignKey("strategies.name"))
    version: Mapped[str] = mapped_column(String(50))
    source_hash: Mapped[str] = mapped_column(String(64))
    params_hash: Mapped[str] = mapped_column(String(64))
    params: Mapped[dict[str, Any]]
    symbol: Mapped[str] = mapped_column(String(30))  # primary symbol for gates and paper
    timeframe: Mapped[str] = mapped_column(String(10))
    stage: Mapped[str] = mapped_column(String(20), default="backtest")
    created_ts: Mapped[int] = mapped_column(Integer)
    updated_ts: Mapped[int] = mapped_column(Integer)


class RunRow(Base):
    __tablename__ = "runs"
    __table_args__ = (Index("ix_runs_version", "version_id"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    version_id: Mapped[int] = mapped_column(ForeignKey("versions.id"))
    kind: Mapped[str] = mapped_column(String(20))  # backtest | paper
    purpose: Mapped[str] = mapped_column(String(40))  # manual, g1, holdout, fees2x, symbol, ...
    symbol: Mapped[str] = mapped_column(String(30))
    timeframe: Mapped[str] = mapped_column(String(10))
    start_ts: Mapped[int] = mapped_column(Integer)
    end_ts: Mapped[int] = mapped_column(Integer)
    config: Mapped[dict[str, Any]]
    metrics: Mapped[dict[str, Any]]
    n_trades: Mapped[int] = mapped_column(Integer, default=0)
    n_rejected: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(20), default="finished")  # running for paper
    created_ts: Mapped[int] = mapped_column(Integer)


class TradeRow(Base):
    __tablename__ = "trades"
    __table_args__ = (Index("ix_trades_run", "run_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"))
    symbol: Mapped[str] = mapped_column(String(30))
    side: Mapped[str] = mapped_column(String(5))
    entry_ts: Mapped[int] = mapped_column(Integer)
    exit_ts: Mapped[int] = mapped_column(Integer)
    qty: Mapped[float] = mapped_column(Float)
    entry_price: Mapped[float] = mapped_column(Float)
    exit_price: Mapped[float] = mapped_column(Float)
    gross_pnl: Mapped[float] = mapped_column(Float)
    fees: Mapped[float] = mapped_column(Float)
    funding: Mapped[float] = mapped_column(Float)
    net_pnl: Mapped[float] = mapped_column(Float)
    exit_reason: Mapped[str] = mapped_column(String(20))
    bars_held: Mapped[int] = mapped_column(Integer)


class EquityRow(Base):
    __tablename__ = "equity_points"

    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"), primary_key=True)
    ts: Mapped[int] = mapped_column(Integer, primary_key=True)
    equity: Mapped[float] = mapped_column(Float)


class SweepRow(Base):
    __tablename__ = "sweeps"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    strategy: Mapped[str] = mapped_column(String(100))
    version: Mapped[str] = mapped_column(String(50))
    source_hash: Mapped[str] = mapped_column(String(64))
    symbol: Mapped[str] = mapped_column(String(30))
    timeframe: Mapped[str] = mapped_column(String(10))
    start_ts: Mapped[int] = mapped_column(Integer)
    end_ts: Mapped[int] = mapped_column(Integer)
    method: Mapped[str] = mapped_column(String(20))
    objective: Mapped[str] = mapped_column(String(30))
    config: Mapped[dict[str, Any]]
    n_points: Mapped[int] = mapped_column(Integer)
    seconds: Mapped[float] = mapped_column(Float)
    created_ts: Mapped[int] = mapped_column(Integer)


class SweepPointRow(Base):
    __tablename__ = "sweep_points"
    __table_args__ = (Index("ix_sweep_points_sweep", "sweep_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    sweep_id: Mapped[int] = mapped_column(ForeignKey("sweeps.id", ondelete="CASCADE"))
    params: Mapped[dict[str, Any]]
    metrics: Mapped[dict[str, Any]]
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class WalkForwardRow(Base):
    __tablename__ = "walkforwards"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    strategy: Mapped[str] = mapped_column(String(100))
    version: Mapped[str] = mapped_column(String(50))
    source_hash: Mapped[str] = mapped_column(String(64))
    symbol: Mapped[str] = mapped_column(String(30))
    timeframe: Mapped[str] = mapped_column(String(10))
    start_ts: Mapped[int] = mapped_column(Integer)
    end_ts: Mapped[int] = mapped_column(Integer)
    config: Mapped[dict[str, Any]]
    folds: Mapped[list[Any]]
    is_sharpe: Mapped[float | None] = mapped_column(Float, nullable=True)
    oos_sharpe: Mapped[float | None] = mapped_column(Float, nullable=True)
    oos_return: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_ts: Mapped[int] = mapped_column(Integer)


class GateCheckRow(Base):
    __tablename__ = "gate_checks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    version_id: Mapped[int] = mapped_column(ForeignKey("versions.id"))
    gate: Mapped[str] = mapped_column(String(10))
    passed: Mapped[bool] = mapped_column(Boolean)
    checks: Mapped[list[Any]]
    created_ts: Mapped[int] = mapped_column(Integer)


class StageHistoryRow(Base):
    __tablename__ = "stage_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    version_id: Mapped[int] = mapped_column(ForeignKey("versions.id"))
    from_stage: Mapped[str | None] = mapped_column(String(20), nullable=True)
    to_stage: Mapped[str] = mapped_column(String(20))
    reason: Mapped[str] = mapped_column(Text)
    ts: Mapped[int] = mapped_column(Integer)


class RobustnessRow(Base):
    """A robustness report (consistency scorecards, deflated Sharpe, neighbours,
    Monte Carlo) for a version, as JSON."""

    __tablename__ = "robustness_reports"
    __table_args__ = (Index("ix_robustness_version", "version_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    version_id: Mapped[int] = mapped_column(ForeignKey("versions.id"))
    created_ts: Mapped[int] = mapped_column(Integer)
    report: Mapped[dict[str, Any]]


class AlertRow(Base):
    __tablename__ = "alerts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[int] = mapped_column(Integer)
    level: Mapped[str] = mapped_column(String(10))  # info | warning | error | critical
    source: Mapped[str] = mapped_column(String(50))
    message: Mapped[str] = mapped_column(Text)
    version_id: Mapped[int | None] = mapped_column(Integer, nullable=True)


class ControlRow(Base):
    """Small key/value flags shared between processes (kill switch, runner heartbeat)."""

    __tablename__ = "control"

    key: Mapped[str] = mapped_column(String(50), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    ts: Mapped[int] = mapped_column(Integer)


# ---------- paper trading state ----------


class PaperDeploymentRow(Base):
    """One strategy version assigned to one symbol in the paper runner. A version may
    have several; a symbol has at most one active deployment."""

    __tablename__ = "paper_deployments"
    __table_args__ = (Index("ix_paper_deployments_version", "version_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    version_id: Mapped[int] = mapped_column(ForeignKey("versions.id"))
    symbol: Mapped[str] = mapped_column(String(30))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    reason: Mapped[str] = mapped_column(Text, default="")
    created_ts: Mapped[int] = mapped_column(Integer)


class PaperStrategyRow(Base):
    """The runner state of one deployment (a version on one symbol)."""

    __tablename__ = "paper_strategies"

    deployment_id: Mapped[int] = mapped_column(ForeignKey("paper_deployments.id"), primary_key=True)
    version_id: Mapped[int] = mapped_column(ForeignKey("versions.id"))
    run_id: Mapped[str] = mapped_column(String(40))
    symbol: Mapped[str] = mapped_column(String(30))
    timeframe: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(20))  # running | paused | stopped | error
    status_reason: Mapped[str] = mapped_column(Text, default="")
    capital: Mapped[float] = mapped_column(Float)
    ledger: Mapped[dict[str, Any]]  # serialized Ledger
    last_bar_ts: Mapped[int] = mapped_column(Integer, default=0)
    last_signals: Mapped[list[Any]]
    fill_cursor_ts: Mapped[int] = mapped_column(Integer, default=0)
    day: Mapped[str] = mapped_column(String(10), default="")
    day_start_equity: Mapped[float] = mapped_column(Float, default=0)
    peak_equity: Mapped[float] = mapped_column(Float, default=0)
    updated_ts: Mapped[int] = mapped_column(Integer)


class PaperOrderRow(Base):
    """Every order the runner sends. Written before sending (status "submitting"),
    so a crash between sending and recording never loses track of an order."""

    __tablename__ = "paper_orders"
    __table_args__ = (Index("ix_paper_orders_deployment", "deployment_id"),)

    link_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    deployment_id: Mapped[int] = mapped_column(Integer)
    exchange_id: Mapped[str] = mapped_column(String(64), default="")
    symbol: Mapped[str] = mapped_column(String(30))
    side: Mapped[str] = mapped_column(String(5))
    type: Mapped[str] = mapped_column(String(10))
    qty: Mapped[float] = mapped_column(Float)
    price: Mapped[float | None] = mapped_column(Float, nullable=True)
    stop_loss: Mapped[float | None] = mapped_column(Float, nullable=True)
    take_profit: Mapped[float | None] = mapped_column(Float, nullable=True)
    reduce_only: Mapped[bool] = mapped_column(Boolean, default=False)
    tag: Mapped[str] = mapped_column(String(50), default="")
    # submitting | open | filled | cancelled | rejected | failed (never reached the exchange)
    status: Mapped[str] = mapped_column(String(20))
    filled_qty: Mapped[float] = mapped_column(Float, default=0)
    avg_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    reason: Mapped[str] = mapped_column(Text, default="")
    created_ts: Mapped[int] = mapped_column(Integer)
    updated_ts: Mapped[int] = mapped_column(Integer)


class PaperFillRow(Base):
    __tablename__ = "paper_fills"
    __table_args__ = (Index("ix_paper_fills_deployment", "deployment_id"),)

    exec_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    deployment_id: Mapped[int] = mapped_column(Integer)  # -1 = an execution not ours
    link_id: Mapped[str] = mapped_column(String(40))
    symbol: Mapped[str] = mapped_column(String(30))
    side: Mapped[str] = mapped_column(String(5))
    qty: Mapped[float] = mapped_column(Float)
    price: Mapped[float] = mapped_column(Float)
    fee: Mapped[float] = mapped_column(Float)
    exec_type: Mapped[str] = mapped_column(String(20))
    reason: Mapped[str] = mapped_column(String(20))
    ts: Mapped[int] = mapped_column(Integer)


class RegistrySchemaError(RuntimeError):
    """The registry file has a layout this release cannot open safely."""


OLD_PAPER_TABLES = ("paper_strategies", "paper_orders", "paper_fills")


def _migrate_paper_layout(engine: Engine, path: Path | str) -> bool:
    """Paper tables from before deployments (keyed by version): drop them if they are
    empty, refuse to open otherwise. Returns True when they were dropped."""
    insp = inspect(engine)
    if not insp.has_table("paper_strategies"):
        return False
    if "deployment_id" in {c["name"] for c in insp.get_columns("paper_strategies")}:
        return False
    with engine.begin() as con:
        present = [t for t in OLD_PAPER_TABLES if insp.has_table(t)]
        rows = sum(con.execute(text(f"SELECT COUNT(*) FROM {t}")).scalar_one() for t in present)
        if rows:
            raise RegistrySchemaError(
                f"{path} has paper-trading state in the old one-row-per-version layout; "
                "finish it with the previous release (incubator kill, then paper reset "
                "for each version) before upgrading"
            )
        for t in present:
            con.execute(text(f"DROP TABLE {t}"))
    return True


def _deploy_paper_versions(engine: Engine) -> None:
    """After the migration: each version in stage paper keeps trading its own symbol."""
    with engine.begin() as con:
        con.execute(
            text(
                "INSERT INTO paper_deployments (version_id, symbol, active, reason, created_ts) "
                "SELECT id, symbol, 1, 'migrated', CAST(strftime('%s','now') AS INTEGER) * 1000 "
                "FROM versions WHERE stage = 'paper' ORDER BY id"
            )
        )


def make_engine(path: Path | str) -> Engine:
    """Engine for the registry file (":memory:" for tests), tables created."""
    if str(path) == ":memory:":
        url = "sqlite+pysqlite:///:memory:"
    else:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        url = f"sqlite+pysqlite:///{p.as_posix()}"
    kwargs: dict[str, Any] = {"connect_args": {"timeout": 30, "check_same_thread": False}}
    if url.endswith(":memory:"):
        kwargs["poolclass"] = StaticPool  # one shared in-memory database
    engine = create_engine(url, **kwargs)

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_conn: Any, _record: Any) -> None:
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        if url.endswith(":memory:"):
            cur.execute("PRAGMA journal_mode=MEMORY")
        else:
            cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.close()

    migrated = _migrate_paper_layout(engine, path)
    Base.metadata.create_all(engine)
    if migrated:
        _deploy_paper_versions(engine)
    return engine
