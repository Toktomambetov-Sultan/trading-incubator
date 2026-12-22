"""Candle timeframes and their mapping to Bybit V5 kline intervals.

Only fixed-length timeframes from 1m to 1d are supported (spec: candle-based
strategies, 1m to 1d). Weekly and monthly bars have irregular lengths and are
left out on purpose.
"""

from __future__ import annotations

from enum import StrEnum

MINUTE_MS = 60_000


class Timeframe(StrEnum):
    M1 = "1m"
    M3 = "3m"
    M5 = "5m"
    M15 = "15m"
    M30 = "30m"
    H1 = "1h"
    H2 = "2h"
    H4 = "4h"
    H6 = "6h"
    H12 = "12h"
    D1 = "1d"

    @property
    def minutes(self) -> int:
        return _MINUTES[self]

    @property
    def ms(self) -> int:
        """Length of one candle in milliseconds."""
        return self.minutes * MINUTE_MS

    @property
    def bybit_interval(self) -> str:
        """The `interval` value Bybit's /v5/market/kline expects."""
        return "D" if self is Timeframe.D1 else str(self.minutes)

    @classmethod
    def parse(cls, value: str) -> Timeframe:
        try:
            return cls(value.strip().lower())
        except ValueError:
            allowed = ", ".join(t.value for t in cls)
            raise ValueError(f"unknown timeframe {value!r}; use one of: {allowed}") from None


_MINUTES: dict[Timeframe, int] = {
    Timeframe.M1: 1,
    Timeframe.M3: 3,
    Timeframe.M5: 5,
    Timeframe.M15: 15,
    Timeframe.M30: 30,
    Timeframe.H1: 60,
    Timeframe.H2: 120,
    Timeframe.H4: 240,
    Timeframe.H6: 360,
    Timeframe.H12: 720,
    Timeframe.D1: 1440,
}


def floor_to_tf(ts_ms: int, tf: Timeframe) -> int:
    """Start of the candle that contains `ts_ms` (candles are aligned to UTC epoch)."""
    return ts_ms - ts_ms % tf.ms
