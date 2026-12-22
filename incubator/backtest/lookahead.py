"""Look-ahead detection by truncation.

A strategy that only uses past data makes the same decisions on bars 0..k-1
whether or not bars k, k+1, ... exist. This runs the strategy on the full data
and on several truncated copies and reports every bar where its intents differ.
It catches peeking through any route, including private engine state, not
just through indicators.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

import pandas as pd

from incubator.backtest.config import BacktestConfig
from incubator.backtest.engine import run_backtest
from incubator.core.models import Instrument, Intent
from incubator.core.timeframes import Timeframe
from incubator.sdk.strategy import AnyStrategy


def find_lookahead(
    make_strategy: Callable[[], AnyStrategy],
    data: pd.DataFrame,
    *,
    symbol: str,
    timeframe: Timeframe,
    instrument: Instrument,
    cfg: BacktestConfig | None = None,
    cuts: Sequence[int] | None = None,
) -> list[str]:
    """Return a description of each mismatch; an empty list means no look-ahead found."""
    cfg = (cfg or BacktestConfig()).model_copy(update={"close_at_end": False})
    n = len(data)
    cuts = cuts or sorted({n * j // 6 for j in range(1, 6)})

    def intents(df: pd.DataFrame) -> dict[int, list[Intent]]:
        out = run_backtest(
            make_strategy(), df, symbol=symbol, timeframe=timeframe, instrument=instrument, cfg=cfg
        )
        return dict(out.intents)

    full = intents(data)
    problems: list[str] = []
    for k in cuts:
        part = intents(data.iloc[:k])
        for i in range(k):
            a, b = full.get(i, []), part.get(i, [])
            if a != b:
                problems.append(f"bar {i}: {a} with all data, {b} with data up to bar {k - 1}")
                break
    return problems
