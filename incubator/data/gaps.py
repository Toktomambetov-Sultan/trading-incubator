"""Gap detection for candle series."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from incubator.core.timeframes import Timeframe


@dataclass(frozen=True)
class Gap:
    """Missing candles between two stored ones. `start`/`end` are the first and
    last missing candle open times (inclusive)."""

    start: int
    end: int
    missing: int


def find_gaps(ts: Sequence[int] | np.ndarray, tf: Timeframe) -> list[Gap]:
    """Return every run of missing candles in a sorted, de-duplicated series."""
    arr = np.asarray(ts, dtype=np.int64)
    if arr.size < 2:
        return []
    diffs = np.diff(arr)
    if (diffs <= 0).any():
        raise ValueError("timestamps must be strictly increasing")
    gaps: list[Gap] = []
    for i in np.flatnonzero(diffs != tf.ms):
        d = int(diffs[i])
        if d % tf.ms:
            raise ValueError(f"misaligned candle at ts={int(arr[i + 1])} for {tf.value}")
        prev = int(arr[i])
        gaps.append(Gap(start=prev + tf.ms, end=int(arr[i + 1]) - tf.ms, missing=d // tf.ms - 1))
    return gaps
