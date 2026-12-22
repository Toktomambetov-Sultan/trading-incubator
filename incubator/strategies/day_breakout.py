"""Opening-range breakout for day trading on 15m bars.

Each UTC day, the high and low of its first `range_hours` form the range. The first
close of the day beyond the range (plus a buffer of ATRs) opens a trade in that
direction, if it agrees with the trend EMA. Every entry carries a stop: the tighter
of the opposite side of the range and `stop_atr` ATRs. Exits: a take-profit at
`target_r` times the risk, an optional ATR trailing stop, and a time stop after
`max_hold_hours` (at most three days).
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from incubator.core.models import Bar, Intent, StopsIntent
from incubator.sdk import indicators as ta
from incubator.sdk.context import Context
from incubator.sdk.strategy import IndicatorValues, Params, Strategy, param
from incubator.strategies._common import HOUR_MS, time_stop_hit, trail

DAY_MS = 24 * HOUR_MS


class DayBreakoutParams(Params):
    range_hours: int = param(8, low=2, high=12, step=1, description="opening range length")
    buffer_atr: float = param(0.1, low=0.0, high=1.0, step=0.05, description="break buffer")
    atr_period: int = param(14, low=5, high=50, step=1)
    stop_atr: float = param(2.0, low=0.5, high=5.0, step=0.25, description="stop = ATR x this")
    target_r: float = param(2.0, low=0.0, high=5.0, step=0.5, description="0 = no target")
    trail_atr: float = param(0.0, low=0.0, high=5.0, step=0.5, description="0 = no trail")
    trend_ema: int = param(200, low=50, high=800, step=50, description="trend filter EMA")
    max_hold_hours: int = param(72, low=12, high=72, step=12, description="time stop")
    allocation: float = param(0.5, low=0.05, high=1.0, description="share of equity per trade")
    allow_short: bool = True


def opening_range(
    ts: np.ndarray, high: np.ndarray, low: np.ndarray, range_hours: int, bar_ms: int
) -> tuple[np.ndarray, np.ndarray]:
    """Range high/low of each UTC day's first range_hours, defined only on that day's
    bars after the window (so only past bars feed it) and only if no window bar is
    missing."""
    day = ts // DAY_MS
    in_window = (ts % DAY_MS) < range_hours * HOUR_MS
    frame = pd.DataFrame({"day": day, "high": high, "low": low, "w": in_window})
    win = (
        frame[frame["w"]]
        .groupby("day")
        .agg(rh=("high", "max"), rl=("low", "min"), n=("high", "size"))
    )
    win = win[win["n"] == range_hours * HOUR_MS // bar_ms]
    rh = pd.Series(day).map(win["rh"]).to_numpy(dtype=float, copy=True)
    rl = pd.Series(day).map(win["rl"]).to_numpy(dtype=float, copy=True)
    rh[in_window] = np.nan
    rl[in_window] = np.nan
    return rh, rl


def first_of_day(cond: np.ndarray, ts: np.ndarray) -> np.ndarray:
    """1.0 on the first bar of each UTC day where cond holds, else 0.0."""
    day = pd.Series(ts // DAY_MS)
    count = pd.Series(cond.astype(int)).groupby(day).cumsum().to_numpy(dtype=np.int64)
    out: np.ndarray = (cond & (count == 1)).astype(float)
    return out


class DayBreakout(Strategy[DayBreakoutParams]):
    name = "day_breakout"
    version = "1"
    params_model = DayBreakoutParams
    symbols = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
    timeframe = "15m"

    @property
    def warmup_bars(self) -> int:
        return max(self.params.trend_ema, self.params.atr_period) + 1

    def indicators(self, data: pd.DataFrame) -> dict[str, IndicatorValues]:
        p = self.params
        ts = data["ts"].to_numpy(dtype=np.int64)
        bar_ms = int(np.median(np.diff(ts))) if len(ts) > 1 else 15 * 60_000
        close = data["close"].to_numpy(dtype=float)
        atr = ta.atr(data["high"], data["low"], data["close"], p.atr_period)
        rh, rl = opening_range(
            ts, data["high"].to_numpy(float), data["low"].to_numpy(float), p.range_hours, bar_ms
        )
        buf = p.buffer_atr * atr.to_numpy(dtype=float) if p.buffer_atr else 0.0
        with np.errstate(invalid="ignore"):
            up = close > rh + buf
            down = close < rl - buf
        return {
            "range_high": rh,
            "range_low": rl,
            "first_up": first_of_day(up, ts),
            "first_down": first_of_day(down, ts),
            "ema": ta.ema(data["close"], p.trend_ema),
            "atr": atr,
        }

    def on_bar(self, bar: Bar, ctx: Context) -> list[Intent]:
        p = self.params
        pos = ctx.position
        atr, ema = ctx.ind("atr"), ctx.ind("ema")
        if not pos.is_flat and time_stop_hit(
            bar.ts, ctx.timeframe.ms, pos.entry_ts, p.max_hold_hours
        ):
            return ctx.target_position(0, tag="time stop")
        if math.isnan(atr) or math.isnan(ema):
            return []
        close = bar.close
        qty = ctx.qty_for_notional(ctx.equity * p.allocation)
        if ctx.ind("first_up") > 0 and close > ema and not pos.is_long:
            stop = max(ctx.ind("range_low"), close - p.stop_atr * atr)
            tp = close + p.target_r * (close - stop) if p.target_r > 0 else None
            return ctx.target_position(qty, stop_loss=stop, take_profit=tp, tag="long")
        if p.allow_short and ctx.ind("first_down") > 0 and close < ema and not pos.is_short:
            stop = min(ctx.ind("range_high"), close + p.stop_atr * atr)
            tp = close - p.target_r * (stop - close) if p.target_r > 0 else None
            if tp is not None and tp <= 0:
                tp = None
            return ctx.target_position(-qty, stop_loss=stop, take_profit=tp, tag="short")
        if not pos.is_flat and p.trail_atr > 0:
            new = trail(pos.stop_loss, close, atr, p.trail_atr, pos.is_long)
            if new is not None and new > 0 and new != pos.stop_loss:
                return [StopsIntent(stop_loss=new, take_profit=pos.take_profit)]
        return []
