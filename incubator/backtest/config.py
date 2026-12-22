"""Backtest settings: capital, leverage and cost model."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class BacktestConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    initial_capital: float = Field(default=10_000.0, gt=0)
    leverage: float = Field(default=1.0, gt=0, le=100)
    # Bybit standard (non-VIP) derivatives fees.
    taker_fee: float = Field(default=0.00055, ge=0)
    maker_fee: float = Field(default=0.0002, ge=-0.001)
    fee_multiplier: float = Field(default=1.0, ge=0, description="2.0 = fees doubled")
    slippage_ticks: int = Field(default=1, ge=0, description="applied to every taker fill")
    funding: bool = True
    # Used at 00:00, 08:00 and 16:00 UTC when no funding history is stored.
    fallback_funding_rate: float = 0.0001
    maintenance_margin_rate: float = Field(default=0.005, ge=0, lt=1)
    close_at_end: bool = True
    # Recompute indicators on prefixes of the data and refuse look-ahead.
    check_causality: bool = True

    @property
    def taker(self) -> float:
        return self.taker_fee * self.fee_multiplier

    @property
    def maker(self) -> float:
        return self.maker_fee * self.fee_multiplier
