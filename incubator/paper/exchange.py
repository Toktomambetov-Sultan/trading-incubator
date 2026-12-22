"""Exchange adapter interface used by the paper runner.

BybitDemoAdapter (bybit_adapter.py) is the v1 implementation; SimExchange
(sim_exchange.py) is an in-memory exchange for tests and dry runs. The
backtester uses SimBroker instead and never talks to an adapter.

All methods are synchronous (pybit is); the runner calls them in a thread.
Quantities are positive; position quantity is signed (+ long, - short).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Literal, Protocol

import pandas as pd
from pydantic import BaseModel

from incubator.core.models import Instrument, Side
from incubator.core.timeframes import Timeframe

OrderStatus = Literal["open", "filled", "cancelled", "rejected"]


class AccountCheck(BaseModel):
    environment: Literal["demo", "live"]
    read_only: bool
    can_withdraw: bool
    equity: float  # USD
    available: float


class OrderRequest(BaseModel):
    link_id: str
    symbol: str
    side: Side
    type: Literal["market", "limit"]
    qty: float
    price: float | None = None
    stop_loss: float | None = None
    take_profit: float | None = None
    reduce_only: bool = False


class ExOrder(BaseModel):
    link_id: str
    exchange_id: str
    symbol: str
    side: Side
    type: str
    qty: float
    price: float | None
    status: OrderStatus
    filled_qty: float = 0.0
    avg_price: float | None = None
    reason: str = ""


class ExPosition(BaseModel):
    symbol: str
    qty: float  # signed
    entry_price: float
    stop_loss: float | None = None
    take_profit: float | None = None
    mark_price: float | None = None


class ExFill(BaseModel):
    exec_id: str
    link_id: str  # "" for exchange-created closes (stop-loss, take-profit, liquidation)
    symbol: str
    side: Side
    qty: float
    price: float
    fee: float  # > 0 paid
    ts: int
    exec_type: str  # Trade | Funding | BustTrade | ...
    stop_type: str = ""  # StopLoss | TakeProfit | ... for exchange-created closes


class ExchangeError(RuntimeError):
    """An API call failed. `code` is the exchange's error code when known."""

    def __init__(self, message: str, code: int | None = None, *, transient: bool = False):
        super().__init__(message)
        self.code = code
        self.transient = transient  # network / server error: the request may have landed


class DuplicateOrderError(ExchangeError):
    """The link id was already used: the order was placed before."""


BarCallback = Callable[[str, Timeframe, dict[str, float]], None]
NudgeCallback = Callable[[str], None]


class ExchangeAdapter(Protocol):
    name: str

    def check_account(self) -> AccountCheck: ...

    def get_instrument(self, symbol: str) -> Instrument: ...

    def get_candles(self, symbol: str, tf: Timeframe, start: int, end: int) -> pd.DataFrame:
        """Closed candles with open time in [start, end], oldest first."""
        ...

    def set_leverage(self, symbol: str, leverage: float) -> None: ...

    def place_order(self, req: OrderRequest) -> ExOrder: ...

    def get_order(self, symbol: str, link_id: str) -> ExOrder | None:
        """The order with this link id, open or closed; None if it never landed."""
        ...

    def open_orders(self, symbol: str) -> list[ExOrder]: ...

    def cancel_order(self, symbol: str, link_id: str) -> None: ...

    def get_positions(self, symbols: list[str]) -> list[ExPosition]: ...

    def set_stops(self, symbol: str, stop_loss: float | None, take_profit: float | None) -> None:
        """Set the position's stop-loss / take-profit; None removes it."""
        ...

    def get_fills(self, symbol: str, since_ts: int) -> list[ExFill]:
        """Executions at or after since_ts, oldest first."""
        ...

    def stream(
        self, bars: list[tuple[str, Timeframe]], on_bar: BarCallback, on_nudge: NudgeCallback
    ) -> None:
        """Start pushing closed bars and private order/execution nudges (background threads)."""
        ...

    def close(self) -> None: ...
