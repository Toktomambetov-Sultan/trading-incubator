"""Indicators against straightforward loop implementations of the textbook formulas."""

import math

import numpy as np
import pandas as pd
import pytest

from incubator.sdk import indicators as ta
from tests.helpers import random_walk

D = random_walk(300, seed=3)


def ref_wilder(x: list[float], n: int) -> list[float]:
    out = [math.nan] * len(x)
    first = next(i for i, v in enumerate(x) if not math.isnan(v))
    avg = sum(x[first : first + n]) / n
    out[first + n - 1] = avg
    for i in range(first + n, len(x)):
        avg = (avg * (n - 1) + x[i]) / n
        out[i] = avg
    return out


def test_sma_ema() -> None:
    c = D["close"]
    assert ta.sma(c, 10).iloc[9] == pytest.approx(c.iloc[:10].mean())
    assert math.isnan(ta.sma(c, 10).iloc[8])
    e = ta.ema(c, 10)
    k = 2 / 11
    ref = c.iloc[:10].mean()
    for i in range(10, 40):
        ref = c.iloc[i] * k + ref * (1 - k)
    assert e.iloc[39] == pytest.approx(ref)


def test_rsi_matches_wilder() -> None:
    c = D["close"].tolist()
    d = [math.nan] + [c[i] - c[i - 1] for i in range(1, len(c))]
    g = ref_wilder([math.nan if math.isnan(x) else max(x, 0) for x in d], 14)
    lo = ref_wilder([math.nan if math.isnan(x) else max(-x, 0) for x in d], 14)
    ref = [
        100 - 100 / (1 + a / b) if not math.isnan(a) else math.nan
        for a, b in zip(g, lo, strict=True)
    ]
    got = ta.rsi(D["close"], 14).tolist()
    assert np.allclose(got, ref, equal_nan=True)
    assert math.isnan(got[13]) and not math.isnan(got[14])


def test_rsi_edge_cases() -> None:
    up = pd.Series(np.arange(1, 40, dtype=float))
    assert ta.rsi(up, 14).iloc[-1] == 100
    flat = pd.Series(np.full(40, 5.0))
    assert ta.rsi(flat, 14).iloc[-1] == 50


def test_atr_matches_wilder() -> None:
    h, lo, c = D["high"].tolist(), D["low"].tolist(), D["close"].tolist()
    tr = [h[0] - lo[0]] + [
        max(h[i] - lo[i], abs(h[i] - c[i - 1]), abs(lo[i] - c[i - 1])) for i in range(1, len(c))
    ]
    assert np.allclose(
        ta.atr(D["high"], D["low"], D["close"], 14), ref_wilder(tr, 14), equal_nan=True
    )


def test_channels() -> None:
    assert ta.highest(D["high"], 20).iloc[30] == D["high"].iloc[11:31].max()
    assert ta.lowest(D["low"], 20).iloc[30] == D["low"].iloc[11:31].min()
