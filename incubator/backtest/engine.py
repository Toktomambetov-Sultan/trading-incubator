"""Event-driven backtest engine: one strategy, one symbol, bar by bar.

For each bar i, in order:
  1. funding events with time in (ts[i-1], ts[i]] are charged on the position
     held, at the open of bar i;
  2. orders decided on earlier bars are executed by the SimBroker over bar i;
  3. strategy.on_fill is called for each of those fills;
  4. equity is marked at the close of bar i;
  5. once i >= warmup_bars, strategy.on_bar(bar i) returns intents, which can
     fill from bar i+1 at the earliest.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from incubator.backtest.broker import SimBroker
from incubator.backtest.config import BacktestConfig
from incubator.core.models import Bar, Instrument, Intent, RunResult
from incubator.core.timeframes import Timeframe
from incubator.evaluation.metrics import compute_metrics
from incubator.sdk.context import Context
from incubator.sdk.strategy import AnyStrategy

log = logging.getLogger(__name__)

FUNDING_HOURS = (0, 8, 16)


class LookAheadError(RuntimeError):
    """An indicator used data from after the bar it was computed for."""


@dataclass
class EngineOutput:
    result: RunResult
    # (bar index, intents) for every bar where on_bar returned something.
    intents: list[tuple[int, list[Intent]]] = field(default_factory=list)
    position: np.ndarray = field(default_factory=lambda: np.zeros(0))


def compute_indicators(strategy: AnyStrategy, data: pd.DataFrame) -> dict[str, np.ndarray]:
    raw = strategy.indicators(data)
    out: dict[str, np.ndarray] = {}
    for name, v in raw.items():
        arr = np.asarray(v.to_numpy() if isinstance(v, pd.Series) else v, dtype="float64")
        if arr.shape != (len(data),):
            raise ValueError(f"indicator {name!r} has shape {arr.shape}, expected ({len(data)},)")
        out[name] = arr
    return out


def check_causality(
    strategy: AnyStrategy, data: pd.DataFrame, full: dict[str, np.ndarray], cuts: int = 4
) -> None:
    """Recompute indicators on prefixes of the data; any value that changes when
    later bars are removed means the indicator looked ahead."""
    n = len(data)
    if n < 8 or not full:
        return
    for k in sorted({max(2, n * j // (cuts + 1)) for j in range(1, cuts + 1)} | {n - 1}):
        part = compute_indicators(strategy, data.iloc[:k].reset_index(drop=True))
        for name, arr in full.items():
            a, b = arr[:k], part[name]
            same = np.isclose(a, b, rtol=1e-9, atol=1e-12, equal_nan=True)
            if not same.all():
                j = int(np.flatnonzero(~same)[0])
                raise LookAheadError(
                    f"{strategy.name}: indicator {name!r} at bar {j} is {a[j]} with all data "
                    f"but {b[j]} with data up to bar {k - 1}: it uses future bars"
                )


def funding_events(
    ts: np.ndarray, funding: pd.DataFrame | None, cfg: BacktestConfig
) -> tuple[np.ndarray, np.ndarray]:
    """Funding times and rates covering the data range."""
    if not cfg.funding or len(ts) == 0:
        return np.zeros(0, dtype="int64"), np.zeros(0)
    lo, hi = int(ts[0]), int(ts[-1])
    if funding is not None and len(funding):
        f = funding[(funding["ts"] > lo) & (funding["ts"] <= hi)]
        if len(f):
            return f["ts"].to_numpy(dtype="int64"), f["rate"].to_numpy(dtype="float64")
    hour = 3_600_000
    times = [
        t for t in range(lo - lo % hour + hour, hi + 1, hour) if (t // hour) % 24 in FUNDING_HOURS
    ]
    return np.asarray(times, dtype="int64"), np.full(len(times), cfg.fallback_funding_rate)


def run_backtest(
    strategy: AnyStrategy,
    data: pd.DataFrame,
    *,
    symbol: str,
    timeframe: Timeframe,
    instrument: Instrument,
    cfg: BacktestConfig | None = None,
    funding: pd.DataFrame | None = None,
    on_progress: Callable[[int, int], None] | None = None,
) -> EngineOutput:
    cfg = cfg or BacktestConfig()
    data = data.reset_index(drop=True)
    n = len(data)
    if n == 0:
        raise ValueError("no candles to backtest")
    ts = data["ts"].to_numpy(dtype="int64")
    o = data["open"].to_numpy(dtype="float64")
    h = data["high"].to_numpy(dtype="float64")
    lo = data["low"].to_numpy(dtype="float64")
    c = data["close"].to_numpy(dtype="float64")
    v = data["volume"].to_numpy(dtype="float64")

    ind = compute_indicators(strategy, data)
    if cfg.check_causality:
        check_causality(strategy, data, ind)

    broker = SimBroker(symbol=symbol, instrument=instrument, cfg=cfg)
    ctx = Context(
        symbol=symbol,
        timeframe=timeframe,
        data=data,
        indicators=ind,
        instrument=instrument,
        account=broker,
    )
    f_ts, f_rate = funding_events(ts, funding, cfg)
    fi = 0
    warmup = strategy.warmup_bars
    equity = np.empty(n)
    position = np.empty(n)
    intents_log: list[tuple[int, list[Intent]]] = []

    strategy.on_start(ctx)
    for i in range(n):
        ctx._i = i
        while fi < len(f_ts) and f_ts[fi] <= ts[i]:
            if i > 0 and f_ts[fi] > ts[i - 1]:
                broker.apply_funding(float(f_rate[fi]), float(o[i]))
            fi += 1
        fills = broker.process_bar(
            i, int(ts[i]), float(o[i]), float(h[i]), float(lo[i]), float(c[i])
        )
        for f in fills:
            strategy.on_fill(f, ctx)
        if i >= warmup:
            bar = Bar.model_construct(
                symbol=symbol,
                timeframe=timeframe,
                ts=int(ts[i]),
                open=float(o[i]),
                high=float(h[i]),
                low=float(lo[i]),
                close=float(c[i]),
                volume=float(v[i]),
            )
            intents = strategy.on_bar(bar, ctx)
            if intents:
                intents_log.append((i, list(intents)))
                if i < n - 1:
                    broker.submit(list(intents), int(ts[i]), i, float(c[i]))
        if cfg.close_at_end and i == n - 1:
            broker.close_position(float(c[i]), int(ts[i]), i)
        equity[i] = broker.equity(float(c[i]))
        position[i] = broker.qty
        if on_progress and i % 10_000 == 0:
            on_progress(i, n)

    start = min(warmup, n - 1)
    metrics = compute_metrics(
        ts=ts[start:],
        equity=equity[start:],
        position=position[start:],
        trades=broker.trades,
        timeframe=timeframe,
        initial_capital=cfg.initial_capital,
        benchmark_start=float(c[start]),
        benchmark_end=float(c[-1]),
    )
    desc = strategy.describe()
    result = RunResult(
        run_id=uuid.uuid4().hex[:12],
        strategy=desc["name"],
        version=desc["version"],
        source_hash=desc["source_hash"],
        params=desc["params"],
        symbol=symbol,
        timeframe=timeframe,
        start_ts=int(ts[start]),
        end_ts=int(ts[-1]),
        config=cfg.model_dump(),
        trades=broker.trades,
        fills=broker.fills,
        rejected_orders=broker.rejected,
        equity_ts=ts[start:].tolist(),
        equity=equity[start:].tolist(),
        metrics=metrics,
    )
    log.info(
        "backtest done",
        extra={
            "strategy": result.strategy,
            "symbol": symbol,
            "tf": timeframe.value,
            "trades": len(result.trades),
            "return": metrics.get("total_return"),
        },
    )
    return EngineOutput(result=result, intents=intents_log, position=position)
