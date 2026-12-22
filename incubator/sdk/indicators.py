"""Causal indicators: each value depends only on that bar and earlier bars.

Implemented here instead of pandas-ta, which pins numba 0.61 (numpy < 2.3)
and cannot be installed next to pandas 3 / numpy 2.5.

Every function takes and returns pandas Series aligned to the input index.
Values are NaN until enough bars exist.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def sma(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=n).mean()


def _seeded_smooth(values: np.ndarray, n: int, alpha: float) -> np.ndarray:
    """Recursive smoothing out[t] = alpha*x[t] + (1-alpha)*out[t-1], seeded with the
    mean of the first n non-NaN values (leading NaNs are skipped)."""
    out = np.full(len(values), np.nan)
    valid = np.flatnonzero(~np.isnan(values))
    if len(valid) < n:
        return out
    first = int(valid[0])
    seed_at = first + n - 1
    tail = values[seed_at:].copy()
    tail[0] = values[first : seed_at + 1].mean()
    out[seed_at:] = pd.Series(tail).ewm(alpha=alpha, adjust=False).mean().to_numpy()
    return out


def ema(s: pd.Series, n: int) -> pd.Series:
    """Exponential moving average seeded with the SMA of the first n values."""
    values = s.to_numpy(dtype="float64")
    return pd.Series(_seeded_smooth(values, n, 2.0 / (n + 1)), index=s.index)


def _wilder(s: pd.Series, n: int) -> pd.Series:
    """Wilder's smoothing (RMA), seeded with the SMA of the first n values."""
    values = s.to_numpy(dtype="float64")
    return pd.Series(_seeded_smooth(values, n, 1.0 / n), index=s.index)


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    """Wilder's RSI, 0..100."""
    delta = close.diff()
    gain = _wilder(delta.clip(lower=0), n)
    loss = _wilder((-delta).clip(lower=0), n)
    with np.errstate(divide="ignore", invalid="ignore"):
        rs = gain / loss
    out = 100 - 100 / (1 + rs)
    # No losses in the window: RSI is 100 (or 50 if there was no movement at all).
    out = out.where(loss != 0, np.where(gain == 0, 50.0, 100.0))
    return out.where(gain.notna())


def true_range(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    prev = close.shift(1)
    tr = pd.concat([high - low, (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)
    tr.iloc[:1] = (high - low).iloc[:1]
    return tr


def atr(high: pd.Series, low: pd.Series, close: pd.Series, n: int = 14) -> pd.Series:
    """Wilder's average true range."""
    return _wilder(true_range(high, low, close), n)


def highest(s: pd.Series, n: int) -> pd.Series:
    """Highest value of the last n bars, including the current one."""
    return s.rolling(n, min_periods=n).max()


def lowest(s: pd.Series, n: int) -> pd.Series:
    """Lowest value of the last n bars, including the current one."""
    return s.rolling(n, min_periods=n).min()
