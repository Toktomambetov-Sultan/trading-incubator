"""Donchian breakout (turtle-style): go long when the close breaks above the
highest high of the previous `entry` bars, short below the lowest low. Exit on
the opposite `exit`-bar channel. An ATR stop-loss is attached and trailed to
the exit channel."""

from __future__ import annotations

import math

import pandas as pd

from incubator.core.models import Bar, Intent, StopsIntent
from incubator.sdk import indicators as ta
from incubator.sdk.context import Context
from incubator.sdk.strategy import IndicatorValues, Params, Strategy, param


class DonchianParams(Params):
    entry: int = param(55, low=10, high=200, step=5, description="breakout channel length")
    exit: int = param(20, low=5, high=100, step=5, description="exit channel length")
    stop_atr: float = param(2.0, low=0.5, high=10.0, step=0.5)
    allocation: float = param(0.95, low=0.05, high=1.0)
    allow_short: bool = True


class DonchianBreakout(Strategy[DonchianParams]):
    name = "donchian_breakout"
    version = "1"
    params_model = DonchianParams
    symbols = ("BTCUSDT", "ETHUSDT")
    timeframe = "1h"

    @property
    def warmup_bars(self) -> int:
        return max(self.params.entry, self.params.exit, 20) + 1

    def indicators(self, data: pd.DataFrame) -> dict[str, IndicatorValues]:
        p = self.params
        h, low, c = data["high"], data["low"], data["close"]
        # Channels of the *previous* bars (shift(1)), so the current bar can break them.
        return {
            "entry_hi": ta.highest(h, p.entry).shift(1),
            "entry_lo": ta.lowest(low, p.entry).shift(1),
            "exit_hi": ta.highest(h, p.exit).shift(1),
            "exit_lo": ta.lowest(low, p.exit).shift(1),
            "atr": ta.atr(h, low, c, 20),
        }

    def on_bar(self, bar: Bar, ctx: Context) -> list[Intent]:
        p = self.params
        vals = [ctx.ind(k) for k in ("entry_hi", "entry_lo", "exit_hi", "exit_lo", "atr")]
        if any(math.isnan(x) for x in vals):
            return []
        entry_hi, entry_lo, exit_hi, exit_lo, atr = vals
        pos = ctx.position
        c = bar.close

        if pos.is_long:
            if c < exit_lo:
                return ctx.target_position(0, tag="exit")
            if pos.stop_loss is None or exit_lo > pos.stop_loss:
                return [StopsIntent(stop_loss=ctx.round_price(exit_lo))]
            return []
        if pos.is_short:
            if c > exit_hi:
                return ctx.target_position(0, tag="exit")
            if pos.stop_loss is None or exit_hi < pos.stop_loss:
                return [StopsIntent(stop_loss=ctx.round_price(exit_hi))]
            return []

        qty = ctx.qty_for_notional(ctx.equity * p.allocation)
        if c > entry_hi:
            return ctx.target_position(qty, stop_loss=c - p.stop_atr * atr, tag="long")
        if p.allow_short and c < entry_lo:
            return ctx.target_position(-qty, stop_loss=c + p.stop_atr * atr, tag="short")
        return []
