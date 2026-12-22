"""Trend pullback for short-term trading on 15m bars.

In an uptrend (fast EMA above slow EMA), wait for a pullback bar (close at or under
the fast EMA, or RSI under `rsi_entry`), then buy the first bar that closes back above
the fast EMA and above the previous close. Shorts mirror this in a downtrend. The
stop is the wider of the recent swing extreme and `stop_atr` ATRs; an ATR trailing
stop follows the trade, and a time stop closes it after `max_hold_hours`.
"""

from __future__ import annotations

import math

import pandas as pd

from incubator.core.models import Bar, Intent, StopsIntent
from incubator.sdk import indicators as ta
from incubator.sdk.context import Context
from incubator.sdk.strategy import IndicatorValues, Params, Strategy, param
from incubator.strategies._common import time_stop_hit, trail


class TrendPullbackParams(Params):
    fast_ema: int = param(50, low=10, high=200, step=10, description="fast EMA")
    slow_ema: int = param(200, low=50, high=800, step=50, description="slow EMA")
    rsi_period: int = param(14, low=5, high=30, step=1)
    rsi_entry: float = param(40, low=20, high=50, step=5, description="pullback RSI level")
    swing_bars: int = param(8, low=3, high=30, step=1, description="swing low/high lookback")
    atr_period: int = param(14, low=5, high=50, step=1)
    stop_atr: float = param(2.0, low=0.5, high=5.0, step=0.25, description="stop = ATR x this")
    trail_atr: float = param(2.5, low=0.0, high=6.0, step=0.5, description="0 = no trail")
    max_hold_hours: int = param(72, low=12, high=72, step=12, description="time stop")
    allocation: float = param(0.5, low=0.05, high=1.0, description="share of equity per trade")
    allow_short: bool = True


class TrendPullback(Strategy[TrendPullbackParams]):
    name = "trend_pullback"
    version = "1"
    params_model = TrendPullbackParams
    symbols = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
    timeframe = "15m"

    @property
    def warmup_bars(self) -> int:
        p = self.params
        return max(p.slow_ema, p.fast_ema, p.rsi_period, p.atr_period, p.swing_bars) + 1

    def indicators(self, data: pd.DataFrame) -> dict[str, IndicatorValues]:
        p = self.params
        return {
            "fast": ta.ema(data["close"], p.fast_ema),
            "slow": ta.ema(data["close"], p.slow_ema),
            "rsi": ta.rsi(data["close"], p.rsi_period),
            "atr": ta.atr(data["high"], data["low"], data["close"], p.atr_period),
            "swing_low": ta.lowest(data["low"], p.swing_bars),
            "swing_high": ta.highest(data["high"], p.swing_bars),
            "close": data["close"],
        }

    def on_bar(self, bar: Bar, ctx: Context) -> list[Intent]:
        p = self.params
        pos = ctx.position
        if not pos.is_flat and time_stop_hit(
            bar.ts, ctx.timeframe.ms, pos.entry_ts, p.max_hold_hours
        ):
            return ctx.target_position(0, tag="time stop")
        vals = [ctx.ind(n) for n in ("fast", "slow", "rsi", "atr", "swing_low", "swing_high")]
        fast, slow, _, atr, swing_low, swing_high = vals
        fast1, rsi1, close1 = ctx.ind("fast", 1), ctx.ind("rsi", 1), ctx.ind("close", 1)
        if any(math.isnan(x) for x in (*vals, fast1, rsi1, close1)):
            return []
        close = bar.close
        qty = ctx.qty_for_notional(ctx.equity * p.allocation)
        if fast > slow and not pos.is_long:
            pulled = close1 <= fast1 or rsi1 < p.rsi_entry
            if pulled and close > fast and close > close1:
                stop = min(swing_low, close - p.stop_atr * atr)
                return ctx.target_position(qty, stop_loss=stop, tag="long")
        if p.allow_short and fast < slow and not pos.is_short:
            pulled = close1 >= fast1 or rsi1 > 100 - p.rsi_entry
            if pulled and close < fast and close < close1:
                stop = max(swing_high, close + p.stop_atr * atr)
                return ctx.target_position(-qty, stop_loss=stop, tag="short")
        if not pos.is_flat and p.trail_atr > 0:
            new = trail(pos.stop_loss, close, atr, p.trail_atr, pos.is_long)
            if new is not None and new > 0 and new != pos.stop_loss:
                return [StopsIntent(stop_loss=new, take_profit=pos.take_profit)]
        return []
