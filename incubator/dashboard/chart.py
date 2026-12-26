"""Chart workspace endpoints: candles at any display timeframe and a run's
strategy indicators.

Candles are built by time from the coarsest stored timeframe that divides the
requested one (a 4h chart from 1h data, a 5m chart from 1m data), so any frame
the store can support is available without storing it. Requests are windowed
(`end` + `limit`) so the chart can load history lazily while scrolling left.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
from fastapi import APIRouter, HTTPException, Query

from incubator.core.models import DatasetKey
from incubator.core.timeframes import Timeframe
from incubator.data.store import MarketStore
from incubator.registry.repo import Registry
from incubator.sdk.discovery import discover_strategies

MINUTE = 60_000
DAY = 1440 * MINUTE
WEEK = 7 * DAY
# 1970-01-05, the first Monday after the epoch: weeks start on Monday 00:00 UTC
_WEEK_OFFSET = 4 * DAY

DISPLAY_TIMEFRAMES: dict[str, int] = {
    "1m": 1,
    "5m": 5,
    "15m": 15,
    "30m": 30,
    "1h": 60,
    "2h": 120,
    "4h": 240,
    "1d": 1440,
    "1w": 10080,
}


def bucket_start(ts: np.ndarray, tf: str) -> np.ndarray:
    """Open time of the `tf` bar each timestamp falls in (UTC; weeks from Monday)."""
    ts = np.asarray(ts, dtype=np.int64)
    ms = DISPLAY_TIMEFRAMES[tf] * MINUTE
    if tf == "1w":
        return np.asarray((ts - _WEEK_OFFSET) // ms * ms + _WEEK_OFFSET, dtype=np.int64)
    return np.asarray(ts // ms * ms, dtype=np.int64)


def _minutes(tf: str) -> int | None:
    try:
        return Timeframe.parse(tf).minutes
    except ValueError:
        return None


def tf_minutes(tf: str) -> int:
    return Timeframe.parse(tf).minutes


def pick_base(stored: list[str], tf: str) -> str | None:
    """The coarsest stored timeframe whose bars tile `tf` exactly, or None."""
    target = DISPLAY_TIMEFRAMES[tf]
    fits = [(m, s) for s in stored if (m := _minutes(s)) and target % m == 0]
    return max(fits)[1] if fits else None


def resample_time(df: pd.DataFrame, tf: str) -> pd.DataFrame:
    """Aggregate OHLCV candles into `tf` bars by open time."""
    if df.empty:
        return df[["ts", "open", "high", "low", "close", "volume"]].copy()
    g = bucket_start(df["ts"].to_numpy(), tf)
    out = df.groupby(g, sort=True).agg(
        open=("open", "first"),
        high=("high", "max"),
        low=("low", "min"),
        close=("close", "last"),
        volume=("volume", "sum"),
    )
    out.insert(0, "ts", out.index.astype("int64"))
    return out.reset_index(drop=True)


def _is_overlay(values: np.ndarray, close: np.ndarray) -> bool:
    """True when a series lives on the price scale (a moving average, a band),
    false for oscillators and volatility measures."""
    v = values[np.isfinite(values)]
    c = close[np.isfinite(close)]
    if not len(v) or not len(c):
        return False
    ratio = float(np.median(v)) / float(np.median(c))
    return 0.5 <= ratio <= 2.0


def _clean_list(a: np.ndarray, digits: int = 8) -> list[float | None]:
    return [None if not np.isfinite(x) else round(float(x), digits) for x in a]


def chart_router(category: str, store: MarketStore, registry: Registry) -> APIRouter:
    router = APIRouter()

    def stored_frames(symbol: str) -> list[str]:
        return [
            i.key.timeframe.value
            for i in store.list_datasets()
            if i.key.category == category and i.key.symbol == symbol
        ]

    @router.get("/api/chart/symbols")
    def symbols() -> list[dict[str, Any]]:
        by_symbol: dict[str, list[str]] = {}
        for i in store.list_datasets():
            if i.key.category == category:
                by_symbol.setdefault(i.key.symbol, []).append(i.key.timeframe.value)
        out = []
        for sym, stored in sorted(by_symbol.items()):
            stored = sorted(stored, key=lambda s: _minutes(s) or 0)
            frames = [tf for tf in DISPLAY_TIMEFRAMES if pick_base(stored, tf)]
            out.append({"symbol": sym, "stored": stored, "frames": frames})
        return out

    @router.get("/api/chart/candles")
    def candles(
        symbol: str,
        tf: str,
        end: int | None = None,
        limit: int = Query(1500, ge=10, le=20_000),
    ) -> dict[str, Any]:
        if tf not in DISPLAY_TIMEFRAMES:
            raise HTTPException(400, f"timeframe {tf!r}: use one of {list(DISPLAY_TIMEFRAMES)}")
        sym = symbol.upper()
        base = pick_base(stored_frames(sym), tf)
        if base is None:
            raise HTTPException(404, f"no stored candles for {sym} fine enough for {tf}")
        key = DatasetKey(category=category, symbol=sym, timeframe=Timeframe.parse(base))
        info = store.dataset_info(key)
        if info is None:
            raise HTTPException(404, f"no candles for {key}")
        last = info.last_ts if end is None else min(end, info.last_ts)
        ms = DISPLAY_TIMEFRAMES[tf] * MINUTE
        first_bucket = int(bucket_start(np.array([last]), tf)[0]) - (limit - 1) * ms
        df = store.load_candles(key, first_bucket, last)
        out = resample_time(df, tf).tail(limit)
        ts = out["ts"].astype("int64").tolist()
        return {
            "symbol": sym,
            "timeframe": tf,
            "base": base,
            "bar_ms": ms,
            "has_more": bool(ts) and info.first_ts < ts[0],
            "first_ts": info.first_ts,
            "last_ts": info.last_ts,
            "ts": ts,
            "open": out["open"].tolist(),
            "high": out["high"].tolist(),
            "low": out["low"].tolist(),
            "close": out["close"].tolist(),
            "volume": out["volume"].round(6).tolist(),
        }

    @router.get("/api/runs/{run_id}/indicators")
    def indicators(
        run_id: str,
        start: int | None = None,
        end: int | None = None,
        tf: str | None = None,
        limit: int = Query(20_000, ge=10, le=100_000),
    ) -> dict[str, Any]:
        """The run's strategy indicators. With `tf` coarser than the run's own
        timeframe, each chart bar gets the value at its last strategy bar."""
        if tf is not None and tf not in DISPLAY_TIMEFRAMES:
            raise HTTPException(400, f"timeframe {tf!r}: use one of {list(DISPLAY_TIMEFRAMES)}")
        run = registry.get_run(run_id)
        v = registry.get_version(run.version_id) if run else None
        if run is None or v is None:
            raise HTTPException(404, f"no run {run_id}")
        cls = discover_strategies().get(v.strategy)
        if cls is None:
            raise HTTPException(404, f"strategy {v.strategy!r} is not installed")
        strat = cls(v.params)
        run_tf = Timeframe.parse(run.timeframe)
        lo = run.start_ts if start is None else start
        hi = run.end_ts if end is None else end
        lo = max(lo, hi - (limit - 1) * run_tf.ms)
        # enough history before `lo` that recursive indicators (EMA) have settled
        pad = max(strat.warmup_bars * 3, 300) * run_tf.ms
        key = DatasetKey(category=category, symbol=run.symbol, timeframe=run_tf)
        df = store.load_candles(key, lo - pad, hi)
        ts = df["ts"].to_numpy(dtype=np.int64)
        keep = ts >= lo
        if not keep.any():  # nothing stored in the asked window
            return {"timeframe": run_tf.value, "ts": [], "series": []}
        raw = strat.indicators(df)
        out_ts = ts[keep]
        if tf is not None and DISPLAY_TIMEFRAMES[tf] > tf_minutes(run.timeframe):
            buckets = bucket_start(out_ts, tf)
            # index of the last bar in each bucket
            last = np.flatnonzero(np.append(buckets[1:] != buckets[:-1], True))
            pick = np.flatnonzero(keep)[last]
            keep = np.zeros(len(ts), dtype=bool)
            keep[pick] = True
            out_ts = buckets[last]
        close = df["close"].to_numpy(dtype=float)
        series = []
        for name, vals in raw.items():
            a = np.asarray(vals)
            if a.dtype == bool or not np.issubdtype(a.dtype, np.number):
                continue  # flags, not lines
            a = a.astype(float)
            series.append(
                {
                    "name": name,
                    "overlay": _is_overlay(a[keep], close[keep]),
                    "values": _clean_list(a[keep]),
                }
            )
        return {"timeframe": run.timeframe, "ts": out_ts.tolist(), "series": series}

    return router
