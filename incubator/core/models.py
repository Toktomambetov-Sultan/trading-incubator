"""Shared domain model.

Every module uses these types. Timestamps are UTC integer milliseconds.
Milestone 1 defines the market-data types; Signal, Order, Fill, Position,
Trade and RunResult are added with the backtester in Milestone 2.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Literal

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
