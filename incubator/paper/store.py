"""Persistence of the paper runner's state in the registry database, so the
runner survives restarts: per-strategy ledgers, every order (written before it
is sent) and every execution applied."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel
from sqlalchemy import select

from incubator.core.models import Trade
from incubator.registry.db import PaperFillRow, PaperOrderRow, PaperStrategyRow
from incubator.registry.repo import Registry, now_ms

OPEN_STATUSES = ("submitting", "open")


class PaperOrder(BaseModel):
    link_id: str
    version_id: int
    exchange_id: str = ""
    symbol: str
    side: str
    type: str
    qty: float
    price: float | None = None
    stop_loss: float | None = None
    take_profit: float | None = None
    reduce_only: bool = False
    tag: str = ""
    status: str
    filled_qty: float = 0.0
    avg_price: float | None = None
    reason: str = ""
    created_ts: int = 0
    updated_ts: int = 0


class PaperStrategyState(BaseModel):
    version_id: int
    run_id: str
    symbol: str
    timeframe: str
    status: str
    status_reason: str = ""
    capital: float
    ledger: dict[str, Any]
    last_bar_ts: int = 0
    last_signals: list[Any] = []
    fill_cursor_ts: int = 0
    day: str = ""
    day_start_equity: float = 0.0
    peak_equity: float = 0.0
    updated_ts: int = 0


class PaperStore:
    def __init__(self, registry: Registry) -> None:
        self.registry = registry

    # strategies

    def load_strategy(self, version_id: int) -> PaperStrategyState | None:
        with self.registry.session() as s:
            row = s.get(PaperStrategyRow, version_id)
            return PaperStrategyState.model_validate(row, from_attributes=True) if row else None

    def list_strategies(self) -> list[PaperStrategyState]:
        with self.registry.session() as s:
            rows = s.scalars(select(PaperStrategyRow).order_by(PaperStrategyRow.version_id))
            return [PaperStrategyState.model_validate(r, from_attributes=True) for r in rows]

    def save_strategy(self, st: PaperStrategyState) -> None:
        with self.registry.session() as s:
            s.merge(PaperStrategyRow(**{**st.model_dump(), "updated_ts": now_ms()}))

    def delete_strategy(self, version_id: int) -> None:
        with self.registry.session() as s:
            row = s.get(PaperStrategyRow, version_id)
            if row is not None:
                s.delete(row)

    # orders

    def save_order(self, o: PaperOrder) -> None:
        with self.registry.session() as s:
            t = now_ms()
            s.merge(
                PaperOrderRow(
                    **{**o.model_dump(), "created_ts": o.created_ts or t, "updated_ts": t}
                )
            )

    def get_order(self, link_id: str) -> PaperOrder | None:
        with self.registry.session() as s:
            row = s.get(PaperOrderRow, link_id)
            return PaperOrder.model_validate(row, from_attributes=True) if row else None

    def orders(
        self,
        version_id: int | None = None,
        statuses: tuple[str, ...] | None = None,
        limit: int | None = None,
    ) -> list[PaperOrder]:
        q = select(PaperOrderRow).order_by(PaperOrderRow.created_ts.desc())
        if version_id is not None:
            q = q.where(PaperOrderRow.version_id == version_id)
        if statuses:
            q = q.where(PaperOrderRow.status.in_(statuses))
        if limit:
            q = q.limit(limit)
        with self.registry.session() as s:
            return [PaperOrder.model_validate(r, from_attributes=True) for r in s.scalars(q)]

    # fills

    def has_fill(self, exec_id: str) -> bool:
        with self.registry.session() as s:
            return s.get(PaperFillRow, exec_id) is not None

    def add_fill(self, **kw: Any) -> None:
        with self.registry.session() as s:
            s.add(PaperFillRow(**kw))

    def book_fill(
        self, fill: dict[str, Any], state: PaperStrategyState, trades: Sequence[Trade] = ()
    ) -> None:
        """Record an execution together with the strategy state it produced (ledger,
        fill cursor) and the trades it closed, in ONE transaction. A crash can then
        never leave a fill marked as seen while the ledger misses it, or the reverse."""
        with self.registry.session() as s:
            s.add(PaperFillRow(**fill))
            s.merge(PaperStrategyRow(**{**state.model_dump(), "updated_ts": now_ms()}))
            if trades:
                self.registry.append_paper(state.run_id, trades=trades, session=s)

    def fills(self, version_id: int, limit: int = 50) -> list[dict[str, Any]]:
        with self.registry.session() as s:
            rows = s.scalars(
                select(PaperFillRow)
                .where(PaperFillRow.version_id == version_id)
                .order_by(PaperFillRow.ts.desc())
                .limit(limit)
            )
            return [
                {
                    c: getattr(r, c)
                    for c in (
                        "exec_id",
                        "link_id",
                        "side",
                        "qty",
                        "price",
                        "fee",
                        "exec_type",
                        "reason",
                        "ts",
                    )
                }
                for r in rows
            ]
