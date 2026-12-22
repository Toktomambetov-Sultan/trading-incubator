"""Shared domain model.

Every module uses these types. Timestamps are UTC integer milliseconds.
Quantities are in base coin (e.g. BTC); prices and money are in quote coin (USDT).
A position quantity is signed: positive is long, negative is short.

What a strategy returns from on_bar is a list of intents (OrderIntent,
CancelIntent, StopsIntent). These intents are the strategy's signals; the
backtester and the paper runner turn them into Orders and Fills.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from incubator.core.timeframes import Timeframe

Category = Literal["linear", "spot"]


class Candle(BaseModel):
    """One closed OHLCV candle. `ts` is the candle's open time."""

    model_config = ConfigDict(frozen=True)

    ts: int = Field(ge=0)
    open: float = Field(gt=0)
    high: float = Field(gt=0)
    low: float = Field(gt=0)
    close: float = Field(gt=0)
    volume: float = Field(ge=0)  # base coin for USDT perpetuals
    turnover: float = Field(ge=0)  # quote coin (USDT) for USDT perpetuals

    @model_validator(mode="after")
    def _check_range(self) -> Candle:
        if not (self.low <= min(self.open, self.close) and self.high >= max(self.open, self.close)):
            raise ValueError(f"inconsistent OHLC at ts={self.ts}")
        return self


class FundingRate(BaseModel):
    model_config = ConfigDict(frozen=True)

    ts: int = Field(ge=0)
    rate: float


class Instrument(BaseModel):
    """Trading rules for one symbol, from /v5/market/instruments-info."""

    model_config = ConfigDict(frozen=True)

    symbol: str
    category: Category
    tick_size: Decimal
    qty_step: Decimal
    min_order_qty: Decimal
    min_notional: Decimal
    funding_interval_min: int | None = None
    launch_ts: int | None = None


class DatasetKey(BaseModel):
    model_config = ConfigDict(frozen=True)

    category: Category
    symbol: str
    timeframe: Timeframe

    def __str__(self) -> str:
        return f"{self.category}/{self.symbol}/{self.timeframe.value}"


Side = Literal["buy", "sell"]
OrderType = Literal["market", "limit"]
FillReason = Literal["order", "stop_loss", "take_profit", "liquidation", "end"]


class Bar(BaseModel):
    """A closed candle as seen by a strategy."""

    model_config = ConfigDict(frozen=True)

    symbol: str
    timeframe: Timeframe
    ts: int
    open: float
    high: float
    low: float
    close: float
    volume: float


class OrderIntent(BaseModel):
    """Place an order. Decided on bar t, it can fill from the open of bar t+1.

    stop_loss / take_profit are prices attached to the resulting position
    (Bybit position-level TP/SL); they replace any stops already set.
    """

    model_config = ConfigDict(frozen=True)

    side: Side
    qty: float = Field(gt=0)
    type: OrderType = "market"
    price: float | None = Field(default=None, gt=0)
    stop_loss: float | None = Field(default=None, gt=0)
    take_profit: float | None = Field(default=None, gt=0)
    reduce_only: bool = False
    tag: str = ""

    @model_validator(mode="after")
    def _check(self) -> OrderIntent:
        if self.type == "limit" and self.price is None:
            raise ValueError("a limit order needs a price")
        if self.type == "market" and self.price is not None:
            raise ValueError("a market order takes no price")
        return self


class CancelIntent(BaseModel):
    """Cancel open orders: the one with `order_id`, or every open order if None."""

    model_config = ConfigDict(frozen=True)

    order_id: str | None = None


class StopsIntent(BaseModel):
    """Change the stop-loss / take-profit of the open position. None clears a stop."""

    model_config = ConfigDict(frozen=True)

    stop_loss: float | None = Field(default=None, gt=0)
    take_profit: float | None = Field(default=None, gt=0)


Intent = OrderIntent | CancelIntent | StopsIntent


class Order(BaseModel):
    id: str
    symbol: str
    side: Side
    type: OrderType
    qty: float
    price: float | None = None
    stop_loss: float | None = None
    take_profit: float | None = None
    reduce_only: bool = False
    tag: str = ""
    created_ts: int
    status: Literal["new", "filled", "cancelled", "rejected"] = "new"
    reject_reason: str | None = None


class Fill(BaseModel):
    model_config = ConfigDict(frozen=True)

    order_id: str | None  # None for stop-loss, take-profit, liquidation and end fills
    ts: int
    symbol: str
    side: Side
    qty: float
    price: float
    fee: float
    liquidity: Literal["maker", "taker"]
    reason: FillReason


class Position(BaseModel):
    model_config = ConfigDict(frozen=True)

    symbol: str
    qty: float = 0.0
    entry_price: float = 0.0
    stop_loss: float | None = None
    take_profit: float | None = None
    entry_ts: int = 0  # when the current position was opened (or flipped); 0 = flat

    @property
    def is_flat(self) -> bool:
        return self.qty == 0

    @property
    def is_long(self) -> bool:
        return self.qty > 0

    @property
    def is_short(self) -> bool:
        return self.qty < 0


class Trade(BaseModel):
    """One round trip: from flat (or a flip) back to flat (or the next flip)."""

    model_config = ConfigDict(frozen=True)

    symbol: str
    side: Literal["long", "short"]
    entry_ts: int
    exit_ts: int
    qty: float  # largest absolute size held during the trade
    entry_price: float  # average entry
    exit_price: float  # average exit
    gross_pnl: float
    fees: float
    funding: float  # positive = received, negative = paid
    net_pnl: float
    exit_reason: FillReason
    bars_held: int


class RunResult(BaseModel):
    run_id: str
    kind: Literal["backtest", "paper"] = "backtest"
    strategy: str
    version: str
    source_hash: str
    params: dict[str, Any]
    symbol: str
    timeframe: Timeframe
    start_ts: int
    end_ts: int
    config: dict[str, Any]
    trades: list[Trade]
    fills: list[Fill]
    rejected_orders: list[Order]
    equity_ts: list[int]
    equity: list[float]
    metrics: dict[str, float | None]
