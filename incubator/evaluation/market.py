"""Market data for evaluation runs, and the time splits used by validation.

Data is split once into a *tuning* period and a *holdout* period (the most
recent `holdout_fraction` of bars). Sweeps, walk-forward and gate G1 only ever
see the tuning period; the holdout is used once, by gate G2.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from incubator.core.models import Category, DatasetKey, Instrument
from incubator.core.timeframes import Timeframe
from incubator.data.store import MarketStore


@dataclass(frozen=True)
class Market:
    symbol: str
    timeframe: Timeframe
    data: pd.DataFrame  # candles, columns ts/open/high/low/close/volume/turnover
    instrument: Instrument
    funding: pd.DataFrame | None = None

    def __len__(self) -> int:
        return len(self.data)

    @property
    def start_ts(self) -> int:
        return int(self.data["ts"].iloc[0])

    @property
    def end_ts(self) -> int:
        return int(self.data["ts"].iloc[-1])

    def slice(self, start: int, end: int) -> Market:
        """Bars [start, end) by position."""
        return Market(
            self.symbol,
            self.timeframe,
            self.data.iloc[start:end].reset_index(drop=True),
            self.instrument,
            self.funding,
        )


class MissingDataError(LookupError):
    pass


def load_market(
    store: MarketStore,
    category: Category,
    symbol: str,
    timeframe: Timeframe,
    start: int | None = None,
    end: int | None = None,
) -> Market:
    key = DatasetKey(category=category, symbol=symbol, timeframe=timeframe)
    data = store.load_candles(key, start, end)
    instrument = store.get_instrument(category, symbol)
    if data.empty or instrument is None:
        raise MissingDataError(
            f"no stored data for {key}; run `incubator data fetch -s {symbol} -t {timeframe.value}`"
        )
    return Market(symbol, timeframe, data, instrument, store.load_funding(category, symbol))


def holdout_index(n: int, fraction: float) -> int:
    """First bar of the holdout period."""
    if not 0 <= fraction < 1:
        raise ValueError("holdout fraction must be in [0, 1)")
    return n - round(n * fraction)


def split_holdout(m: Market, fraction: float) -> tuple[Market, Market]:
    """(tuning, holdout). The holdout part has no warm-up history; use
    `with_warmup` to run a strategy on it."""
    k = holdout_index(len(m), fraction)
    return m.slice(0, k), m.slice(k, len(m))


def with_warmup(m: Market, start: int, end: int, warmup: int) -> tuple[Market, int]:
    """Bars [start-warmup, end) and the warm-up length actually available.

    Running a strategy on this slice with warmup_bars == returned value means
    its first decision is taken on bar `start`, using only earlier bars as
    history: no trades happen before the evaluated window.
    """
    lo = max(0, start - warmup)
    return m.slice(lo, end), start - lo
