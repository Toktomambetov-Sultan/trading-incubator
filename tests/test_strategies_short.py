"""Short-term 15m strategies: day_breakout and trend_pullback."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
import pytest

from incubator.backtest.engine import run_backtest
from incubator.backtest.lookahead import find_lookahead
from incubator.core.models import OrderIntent
from incubator.core.timeframes import Timeframe
from incubator.strategies._common import time_stop_hit, trail
from incubator.strategies.day_breakout import DayBreakout
from tests.helpers import instrument

M15 = Timeframe.M15.ms
HOUR = 3_600_000
DAY0 = 1_767_225_600_000  # 2026-01-01 00:00 UTC
KW: dict[str, Any] = {"symbol": "BTCUSDT", "timeframe": Timeframe.M15, "instrument": instrument()}


def rw15(n: int, seed: int = 1, drift: float = 0.0, vol: float = 0.003) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = 30_000 * np.exp(np.cumsum(rng.normal(drift, vol, n)))
    open_ = np.concatenate([[30_000.0], close[:-1]])
    spread = np.abs(rng.normal(0, vol / 2, n)) * close
    return pd.DataFrame(
        {
            "ts": DAY0 + np.arange(n) * M15,
            "open": open_.round(1),
            "high": (np.maximum(open_, close) + spread).round(1),
            "low": (np.minimum(open_, close) - spread).round(1),
            "close": close.round(1),
            "volume": 1.0,
            "turnover": close,
        }
    )


class Capture:
    """Wraps a strategy class to record every intent it returns."""

    @staticmethod
    def make(cls: type, params: dict[str, Any], sink: list[Any]) -> Any:
        class C(cls):  # type: ignore[valid-type,misc]
            def on_bar(self, bar, ctx):  # type: ignore[no-untyped-def]
                out = super().on_bar(bar, ctx)
                sink.extend(out)
                return out

        C.name = cls.name
        return C(params)


def entries(intents: list[Any]) -> list[OrderIntent]:
    return [i for i in intents if isinstance(i, OrderIntent) and not i.reduce_only]


# ---------- shared helpers ----------


def test_time_stop_hit() -> None:
    entry = DAY0
    assert not time_stop_hit(DAY0 + 72 * HOUR - 2 * M15, M15, entry, 72)
    assert time_stop_hit(DAY0 + 72 * HOUR - M15, M15, entry, 72)  # this bar closes at 72 h
    assert not time_stop_hit(DAY0 + 100 * HOUR, M15, 0, 72)  # flat


def test_trail_only_tightens() -> None:
    assert trail(95.0, 100.0, 1.0, 2.0, long=True) == 98.0
    assert trail(99.0, 100.0, 1.0, 2.0, long=True) == 99.0
    assert trail(105.0, 100.0, 1.0, 2.0, long=False) == 102.0
    assert trail(101.0, 100.0, 1.0, 2.0, long=False) == 101.0
    assert trail(95.0, 100.0, 1.0, 0.0, long=True) == 95.0
    assert trail(None, 100.0, 1.0, 2.0, long=True) == 98.0


# ---------- day_breakout ----------

DB_SMALL = {"trend_ema": 50, "range_hours": 4, "max_hold_hours": 24}


def test_day_breakout_passes_lookahead_check() -> None:
    data = rw15(1500, seed=7)
    out = run_backtest(DayBreakout(DB_SMALL), data, **KW)
    assert out.result.metrics["trades"] and out.result.metrics["trades"] > 3
    assert find_lookahead(lambda: DayBreakout(DB_SMALL), data, **KW) == []


def test_range_and_first_break_hand_checked() -> None:
    n = 2 * 96
    df = pd.DataFrame(
        {
            "ts": DAY0 + np.arange(n) * M15,
            "open": 100.0,
            "high": 101.0,
            "low": 99.0,
            "close": 100.0,
            "volume": 1.0,
            "turnover": 100.0,
        }
    )
    i_break = 13  # 03:15
    df.loc[i_break, ["close", "high"]] = [103.0, 103.5]
    df.loc[i_break + 1, ["close", "high"]] = [104.0, 104.5]
    ind = DayBreakout({"range_hours": 2, "buffer_atr": 0.0}).indicators(df)
    rh = pd.Series(ind["range_high"])
    assert rh[:8].isna().all()  # 00:00-01:45 is the window itself
    assert rh[8] == 101.0 and pd.Series(ind["range_low"])[8] == 99.0
    up = pd.Series(ind["first_up"]).fillna(0).astype(bool)
    assert list(np.flatnonzero(up[:96])) == [i_break]  # only the day's first break
    assert pd.Series(ind["range_high"])[96 + 8] == 101.0  # next day: its own window


def test_day_breakout_every_entry_has_stop() -> None:
    seen: list[Any] = []
    run_backtest(Capture.make(DayBreakout, DB_SMALL, seen), rw15(3000, seed=3), **KW)
    es = entries(seen)
    assert es and all(e.stop_loss is not None for e in es)


def test_day_breakout_time_stop_fires_at_limit() -> None:
    params = {**DB_SMALL, "max_hold_hours": 12, "target_r": 0, "trail_atr": 0, "stop_atr": 5}
    res = run_backtest(DayBreakout(params), rw15(4000, seed=5, vol=0.0015), **KW).result
    held = [t.exit_ts - t.entry_ts for t in res.trades if t.exit_reason != "end"]
    assert held and max(held) <= 12 * HOUR + M15
    assert any(h >= 12 * HOUR - M15 for h in held)  # some trade ran into the time stop


def test_day_breakout_no_trade_against_trend() -> None:
    seen: list[Any] = []
    falling = rw15(3000, seed=11, drift=-0.0006, vol=0.0012)
    run_backtest(Capture.make(DayBreakout, DB_SMALL, seen), falling, **KW)
    es = entries(seen)
    assert es and all(e.side == "sell" for e in es)


@pytest.mark.parametrize("bad", [{"max_hold_hours": 100}, {"range_hours": 30}])
def test_day_breakout_param_bounds(bad: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        DayBreakout(bad)
