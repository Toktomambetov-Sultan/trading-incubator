"""Dashboard API (FastAPI). Read-only views of the registry and market store,
plus the paper-trading controls added in Milestone 5.

The server binds to 127.0.0.1 only. It never returns secrets: API keys are not
read here at all.

If the Next.js front end has been built (`web/out`), it is served from `/`, so
one process gives the whole dashboard.
"""

from __future__ import annotations

import itertools
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from incubator.core.config import AppConfig
from incubator.core.models import DatasetKey
from incubator.core.timeframes import Timeframe
from incubator.dashboard.chart import chart_router
from incubator.data.store import MarketStore
from incubator.evaluation.sweep import param_space
from incubator.registry.repo import Registry, RunInfo, VersionInfo
from incubator.sdk.discovery import discover_strategies

WEB_OUT = Path(__file__).resolve().parents[2] / "web" / "out"

# Metrics shown in tables; the full set is in each run.
KEY_METRICS = (
    "total_return",
    "cagr",
    "max_drawdown",
    "sharpe",
    "sortino",
    "profit_factor",
    "win_rate",
    "trades",
    "exposure",
    "buy_hold_return",
)


def downsample_minmax(values: np.ndarray, max_points: int) -> np.ndarray:
    """Indexes to keep so a line keeps its peaks and troughs: the min and max of
    each bucket, in order, plus the first and last point."""
    n = len(values)
    if n <= max_points:
        return np.arange(n)
    buckets = max(1, max_points // 2)
    edges = np.linspace(0, n, buckets + 1).astype(int)
    keep = {0, n - 1}
    for a, b in itertools.pairwise(edges.tolist()):
        if b > a:
            seg = values[a:b]
            keep.add(a + int(np.argmin(seg)))
            keep.add(a + int(np.argmax(seg)))
    return np.array(sorted(keep))


def resample_candles(df: pd.DataFrame, max_bars: int) -> tuple[pd.DataFrame, int]:
    """Merge every k consecutive candles (k as small as possible) so at most
    max_bars remain. Returns the frame and k."""
    n = len(df)
    k = max(1, -(-n // max_bars))
    if k == 1:
        return df, 1
    g = np.arange(n) // k
    out = df.groupby(g).agg(
        ts=("ts", "first"),
        open=("open", "first"),
        high=("high", "max"),
        low=("low", "min"),
        close=("close", "last"),
        volume=("volume", "sum"),
    )
    return out.reset_index(drop=True), k


def _clean(v: Any) -> Any:
    if isinstance(v, float) and (np.isnan(v) or np.isinf(v)):
        return None
    return v


def create_app(cfg: AppConfig, *, serve_web: bool = True) -> FastAPI:
    app = FastAPI(
        title="Incubator dashboard", docs_url="/api/docs", openapi_url="/api/openapi.json"
    )
    # The Next.js dev server runs on :3000 during development.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
        allow_methods=["GET", "POST"],
        allow_headers=["*"],
    )
    registry = Registry(cfg.registry.path)
    store = MarketStore(cfg.data.dir)
    app.state.registry = registry
    app.state.store = store
    app.include_router(chart_router(cfg.data.category, store, registry))
    app.state.cfg = cfg

    def ref_run(v: VersionInfo) -> RunInfo | None:
        runs = registry.list_runs(version_id=v.id)
        return next((r for r in runs if r.purpose == "g1"), None) or (runs[0] if runs else None)

    def version_row(v: VersionInfo) -> dict[str, Any]:
        r = ref_run(v)
        return {
            **v.model_dump(),
            "label": v.label,
            "ref_run": r.id if r else None,
            "ref_purpose": r.purpose if r else None,
            "metrics": {k: (r.metrics.get(k) if r else None) for k in KEY_METRICS},
            "n_runs": len(registry.list_runs(version_id=v.id)),
        }

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"ok": True, **registry.counts()}

    @app.get("/api/versions")
    def versions(stage: str | None = None, strategy: str | None = None) -> list[dict[str, Any]]:
        return [version_row(v) for v in registry.list_versions(stage=stage, strategy=strategy)]

    @app.get("/api/versions/{version_id}")
    def version(version_id: int) -> dict[str, Any]:
        v = registry.get_version(version_id)
        if v is None:
            raise HTTPException(404, f"no version #{version_id}")
        return {
            **version_row(v),
            "stage_history": [h.model_dump() for h in registry.stage_history(v.id)],
            "gate_checks": [g.model_dump() for g in registry.gate_checks(v.id)],
            "runs": [r.model_dump() for r in registry.list_runs(version_id=v.id)],
            "robustness": registry.latest_robustness(v.id),
        }

    @app.get("/api/runs")
    def runs(
        kind: str | None = None, limit: int = Query(500, ge=1, le=5000)
    ) -> list[dict[str, Any]]:
        vs = {v.id: v for v in registry.list_versions()}
        out = []
        for r in registry.list_runs(kind=kind, limit=limit):
            v = vs.get(r.version_id)
            out.append(
                {
                    **r.model_dump(exclude={"config"}),
                    "strategy": v.strategy if v else None,
                    "version": v.version if v else None,
                    "stage": v.stage if v else None,
                }
            )
        return out

    @app.get("/api/runs/{run_id}")
    def run(run_id: str) -> dict[str, Any]:
        r = registry.get_run(run_id)
        if r is None:
            raise HTTPException(404, f"no run {run_id}")
        v = registry.get_version(r.version_id)
        return {
            **r.model_dump(),
            "metrics": {k: _clean(x) for k, x in r.metrics.items()},
            "version": v.model_dump() if v else None,
            "trades": [t.model_dump() for t in registry.get_trades(run_id)],
        }

    @app.get("/api/runs/{run_id}/equity")
    def run_equity(run_id: str, max_points: int = Query(4000, ge=10, le=200_000)) -> dict[str, Any]:
        if registry.get_run(run_id) is None:
            raise HTTPException(404, f"no run {run_id}")
        ts, eq = registry.get_equity(run_id)
        if not ts:
            return {"ts": [], "equity": [], "drawdown": [], "points": 0}
        e = np.asarray(eq)
        dd = e / np.maximum.accumulate(e) - 1
        # keep the points that matter for both curves
        idx = np.union1d(
            downsample_minmax(e, max_points // 2), downsample_minmax(dd, max_points // 2)
        )
        t = np.asarray(ts)
        return {
            "ts": t[idx].tolist(),
            "equity": e[idx].round(4).tolist(),
            "drawdown": dd[idx].round(6).tolist(),
            "points": len(ts),
        }

    @app.get("/api/candles")
    def candles(
        symbol: str,
        tf: str,
        start: int | None = None,
        end: int | None = None,
        max_bars: int = Query(6000, ge=100, le=50_000),
    ) -> dict[str, Any]:
        try:
            timeframe = Timeframe.parse(tf)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        key = DatasetKey(category=cfg.data.category, symbol=symbol.upper(), timeframe=timeframe)
        df = store.load_candles(key, start, end)
        if df.empty:
            raise HTTPException(404, f"no candles for {key}")
        out, k = resample_candles(df, max_bars)
        return {
            "symbol": key.symbol,
            "timeframe": timeframe.value,
            "bar_ms": timeframe.ms * k,
            "merged": k,
            "ts": out["ts"].astype("int64").tolist(),
            "open": out["open"].tolist(),
            "high": out["high"].tolist(),
            "low": out["low"].tolist(),
            "close": out["close"].tolist(),
        }

    @app.get("/api/sweeps")
    def sweeps(strategy: str | None = None) -> list[dict[str, Any]]:
        return [s.model_dump() for s in registry.list_sweeps(strategy=strategy)]

    @app.get("/api/sweeps/{sweep_id}")
    def sweep(sweep_id: int) -> dict[str, Any]:
        got = registry.get_sweep(sweep_id)
        if got is None:
            raise HTTPException(404, f"no sweep #{sweep_id}")
        info, points = got
        # parameters that actually vary across the points: the heatmap axes
        keys: list[str] = []
        for p in points:
            for k in p.params:
                if k not in keys:
                    keys.append(k)
        varying = [k for k in keys if len({repr(p.params.get(k)) for p in points}) > 1]
        try:
            ranges = {
                k: {"low": d.low, "high": d.high, "step": d.step}
                for k, d in param_space(discover_strategies()[info.strategy]).items()
            }
        except KeyError:
            ranges = {}
        return {
            **info.model_dump(),
            "varying": varying,
            "ranges": ranges,
            "points": [
                {**p.model_dump(), "metrics": {k: _clean(x) for k, x in p.metrics.items()}}
                for p in points
            ],
        }

    @app.get("/api/walkforwards")
    def walkforwards(strategy: str | None = None) -> list[dict[str, Any]]:
        out = []
        for w in registry.list_walkforwards(strategy=strategy):
            d = w.model_dump()
            d["config"] = {
                k: v for k, v in w.config.items() if k not in ("oos_equity", "oos_equity_ts")
            }
            out.append(d)
        return out

    @app.get("/api/walkforwards/{wf_id}")
    def walkforward(wf_id: int) -> dict[str, Any]:
        for w in registry.list_walkforwards():
            if w.id == wf_id:
                return w.model_dump()
        raise HTTPException(404, f"no walk-forward #{wf_id}")

    @app.get("/api/data")
    def data() -> list[dict[str, Any]]:
        return [
            {
                "category": i.key.category,
                "symbol": i.key.symbol,
                "timeframe": i.key.timeframe.value,
                "first_ts": i.first_ts,
                "last_ts": i.last_ts,
                "rows": i.rows,
                "gaps": i.gaps,
                "missing": i.missing,
                "updated_at": i.updated_at,
            }
            for i in store.list_datasets()
        ]

    @app.get("/api/strategies")
    def strategies() -> list[dict[str, Any]]:
        return [
            {
                "name": n,
                "version": c.version,
                "source_hash": c.source_hash(),
                "timeframe": c.timeframe,
                "symbols": list(c.symbols),
                "params": c.params_model().model_dump(),
            }
            for n, c in discover_strategies().items()
        ]

    @app.get("/api/alerts")
    def alerts(limit: int = Query(100, ge=1, le=1000)) -> list[dict[str, Any]]:
        return [a.model_dump() for a in registry.list_alerts(limit)]

    from incubator.dashboard.paper_routes import add_paper_routes

    add_paper_routes(app, cfg, registry)

    if serve_web and WEB_OUT.is_dir():
        app.mount("/", StaticFiles(directory=WEB_OUT, html=True), name="web")
    return app
