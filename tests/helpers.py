from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any, ClassVar

import numpy as np
import pandas as pd

from incubator.core.models import Bar, Instrument, Intent
from incubator.core.timeframes import Timeframe
from incubator.sdk.context import Context
from incubator.sdk.strategy import Params, Strategy

T0 = 1_640_995_200_000  # 2022-01-01T00:00Z, a funding time
H = Timeframe.H1.ms


def instrument(tick: str = "0.1", step: str = "0.001", min_notional: str = "5") -> Instrument:
    return Instrument(
        symbol="BTCUSDT",
        category="linear",
        tick_size=Decimal(tick),
        qty_step=Decimal(step),
        min_order_qty=Decimal(step),
        min_notional=Decimal(min_notional),
    )


def frame(ohlc: Sequence[tuple[float, float, float, float]], start: int = T0) -> pd.DataFrame:
    rows = [
        {
            "ts": start + i * H,
            "open": o,
            "high": h,
            "low": low,
            "close": c,
            "volume": 1.0,
            "turnover": c,
        }
        for i, (o, h, low, c) in enumerate(ohlc)
    ]
    return pd.DataFrame(rows)


def random_walk(n: int, seed: int = 1, start_price: float = 30_000.0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = start_price * np.exp(np.cumsum(rng.normal(0, 0.006, n)))
    open_ = np.concatenate([[start_price], close[:-1]])
    spread = np.abs(rng.normal(0, 0.004, n)) * close
    high = np.maximum(open_, close) + spread
    low = np.minimum(open_, close) - spread
    return pd.DataFrame(
        {
            "ts": T0 + np.arange(n) * H,
            "open": open_.round(1),
            "high": high.round(1),
            "low": low.round(1),
            "close": close.round(1),
            "volume": 1.0,
            "turnover": close,
        }
    )


class ScriptParams(Params):
    pass


class Script(Strategy[ScriptParams]):
    """Returns pre-set intents at given bar indexes."""

    name = "script"
    params_model = ScriptParams
    schedule: ClassVar[dict[int, list[Intent]]] = {}

    def __init__(self, schedule: Mapping[int, list[Intent]], params: Any = None) -> None:
        super().__init__(params)
        self.plan = dict(schedule)

    def on_bar(self, bar: Bar, ctx: Context) -> list[Intent]:
        return list(self.plan.get(ctx.bar_index, []))
