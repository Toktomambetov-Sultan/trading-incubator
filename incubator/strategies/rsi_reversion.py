"""RSI mean reversion: buy when RSI falls below `oversold`, exit when it rises
above `exit_level`. Optionally the mirror image for shorts. Entries use limit
orders slightly inside the close, with an ATR stop-loss."""

from __future__ import annotations

import math

import pandas as pd

from incubator.core.models import Bar, CancelIntent, Intent, OrderIntent
from incubator.sdk import indicators as ta
from incubator.sdk.context import Context
from incubator.sdk.strategy import IndicatorValues, Params, Strategy, param


class RsiReversionParams(Params):
    period: int = param(14, low=2, high=50, step=1)
    oversold: float = param(30, low=5, high=45, step=5)
    overbought: float = param(70, low=55, high=95, step=5)
    exit_level: float = param(50, low=30, high=70, step=5, description="RSI level to exit")
    trend_sma: int = param(0, low=0, high=500, step=50, description="0 = no trend filter")
    entry_offset_atr: float = param(0.2, low=0.0, high=2.0, step=0.1)
    stop_atr: float = param(3.0, low=0.5, high=10.0, step=0.5)
    allocation: float = param(0.95, low=0.05, high=1.0)
    allow_short: bool = False


class RsiReversion(Strategy[RsiReversionParams]):
    name = "rsi_reversion"
    version = "1"
    params_model = RsiReversionParams
    symbols = ("BTCUSDT", "ETHUSDT")
    timeframe = "1h"

    @property
    def warmup_bars(self) -> int:
        return max(self.params.period, self.params.trend_sma, 14) + 1

    def indicators(self, data: pd.DataFrame) -> dict[str, IndicatorValues]:
        p = self.params
        out: dict[str, IndicatorValues] = {
            "rsi": ta.rsi(data["close"], p.period),
            "atr": ta.atr(data["high"], data["low"], data["close"], 14),
        }
        if p.trend_sma:
            out["trend"] = ta.sma(data["close"], p.trend_sma)
        return out

    def on_bar(self, bar: Bar, ctx: Context) -> list[Intent]:
        p = self.params
        r, atr = ctx.ind("rsi"), ctx.ind("atr")
        if math.isnan(r) or math.isnan(atr):
            return []
        trend = ctx.ind("trend") if p.trend_sma else math.nan
        pos = ctx.position
        out: list[Intent] = []
        if ctx.open_orders():
            out.append(CancelIntent())  # entry limits live for one bar only

        if pos.is_long and r > p.exit_level:
            return [*out, *ctx.target_position(0, tag="exit")]
        if pos.is_short and r < p.exit_level:
            return [*out, *ctx.target_position(0, tag="exit")]
        if not pos.is_flat:
            return out

        qty = ctx.qty_for_notional(ctx.equity * p.allocation)
        if qty <= 0:
            return out
        up_trend = math.isnan(trend) or bar.close > trend
        down_trend = math.isnan(trend) or bar.close < trend
        if r < p.oversold and up_trend:
            price = ctx.round_price(bar.close - p.entry_offset_atr * atr)
            out.append(
                OrderIntent(
                    side="buy",
                    qty=ctx.qty_for_notional(ctx.equity * p.allocation, price),
                    type="limit",
                    price=price,
                    stop_loss=ctx.round_price(price - p.stop_atr * atr),
                    tag="long",
                )
            )
        elif p.allow_short and r > p.overbought and down_trend:
            price = ctx.round_price(bar.close + p.entry_offset_atr * atr)
            out.append(
                OrderIntent(
                    side="sell",
                    qty=qty,
                    type="limit",
                    price=price,
                    stop_loss=ctx.round_price(price + p.stop_atr * atr),
                    tag="short",
                )
            )
        return out
