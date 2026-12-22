"""Moving-average crossover: long when the fast SMA crosses above the slow SMA,
short (if allowed) when it crosses below. Each entry carries an ATR stop-loss."""

from __future__ import annotations

import math

import pandas as pd

from incubator.core.models import Bar, Intent
from incubator.sdk import indicators as ta
from incubator.sdk.context import Context
from incubator.sdk.strategy import IndicatorValues, Params, Strategy, param


class MaCrossParams(Params):
    fast: int = param(20, low=5, high=100, step=5, description="fast SMA length")
    slow: int = param(100, low=20, high=400, step=10, description="slow SMA length")
    atr_period: int = param(14, low=5, high=50, step=1)
    stop_atr: float = param(3.0, low=0.5, high=10.0, step=0.5, description="stop = ATR x this")
    allocation: float = param(0.95, low=0.05, high=1.0, description="share of equity per trade")
    allow_short: bool = True


class MaCross(Strategy[MaCrossParams]):
    name = "ma_cross"
    version = "1"
    params_model = MaCrossParams
    symbols = ("BTCUSDT", "ETHUSDT")
    timeframe = "1h"

    @property
    def warmup_bars(self) -> int:
        return max(self.params.slow, self.params.atr_period) + 1

    def indicators(self, data: pd.DataFrame) -> dict[str, IndicatorValues]:
        p = self.params
        return {
            "fast": ta.sma(data["close"], p.fast),
            "slow": ta.sma(data["close"], p.slow),
            "atr": ta.atr(data["high"], data["low"], data["close"], p.atr_period),
        }

    def on_bar(self, bar: Bar, ctx: Context) -> list[Intent]:
        p = self.params
        f0, s0 = ctx.ind("fast"), ctx.ind("slow")
        f1, s1 = ctx.ind("fast", 1), ctx.ind("slow", 1)
        atr = ctx.ind("atr")
        if any(math.isnan(x) for x in (f0, s0, f1, s1, atr)):
            return []
        crossed_up = f1 <= s1 and f0 > s0
        crossed_down = f1 >= s1 and f0 < s0
        qty = ctx.qty_for_notional(ctx.equity * p.allocation)
        if crossed_up and not ctx.position.is_long:
            return ctx.target_position(qty, stop_loss=bar.close - p.stop_atr * atr, tag="long")
        if crossed_down and not ctx.position.is_short:
            if p.allow_short:
                return ctx.target_position(
                    -qty, stop_loss=bar.close + p.stop_atr * atr, tag="short"
                )
            if ctx.position.is_long:
                return ctx.target_position(0, tag="exit")
        return []
