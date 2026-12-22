"""Dashboard API on a temporary registry and market store."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from incubator.backtest.config import BacktestConfig
from incubator.core.config import AppConfig, DataConfig, RegistryConfig
from incubator.core.models import DatasetKey
from incubator.core.timeframes import Timeframe
from incubator.dashboard.api import create_app, downsample_minmax, resample_candles
from incubator.data.store import MarketStore
from incubator.evaluation.market import Market
from incubator.evaluation.sweep import run_one, run_sweep
from incubator.registry.repo import Registry
from incubator.strategies.ma_cross import MaCross
from tests.helpers import instrument, random_walk


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    df = random_walk(2000, seed=4)
    store = MarketStore(tmp_path / "data")
    store.append_candles(
        DatasetKey(category="linear", symbol="BTCUSDT", timeframe=Timeframe.H1), df
    )
    store.save_instrument(instrument())
    reg = Registry(tmp_path / "reg.db")
    m = Market("BTCUSDT", Timeframe.H1, df, instrument())
    res = run_one(MaCross, {"fast": 10, "slow": 40}, m, BacktestConfig())
    v = reg.get_or_create_version(
        strategy="ma_cross",
        version="1",
        source_hash=MaCross.source_hash(),
        params=res.params,
        symbol="BTCUSDT",
        timeframe="1h",
    )
    reg.save_run(res, v.id, purpose="g1")
    sets = [{"fast": f, "slow": s} for f in (5, 10) for s in (30, 50, 80)]
    pts = run_sweep(MaCross, sets, m, BacktestConfig(), workers=1)
    reg.save_sweep(
        {
            "strategy": "ma_cross",
            "version": "1",
            "source_hash": "x",
            "symbol": "BTCUSDT",
            "timeframe": "1h",
            "start_ts": 0,
            "end_ts": 1,
            "method": "grid",
            "objective": "sharpe",
            "config": {},
            "seconds": 1.0,
        },
        pts,
    )
    reg.close()
    cfg = AppConfig(
        data=DataConfig(dir=tmp_path / "data"), registry=RegistryConfig(path=tmp_path / "reg.db")
    )
    client = TestClient(create_app(cfg, serve_web=False))
    client.run_id = res.run_id  # type: ignore[attr-defined]
    return client


def test_every_stored_run_can_be_opened(client: TestClient) -> None:
    vs = client.get("/api/versions").json()
    assert len(vs) == 1 and vs[0]["stage"] == "backtest" and vs[0]["metrics"]["trades"] > 0
    detail = client.get(f"/api/versions/{vs[0]['id']}").json()
    assert detail["stage_history"][0]["to_stage"] == "backtest"
    runs = client.get("/api/runs").json()
    assert [r["id"] for r in runs] == [client.run_id]  # type: ignore[attr-defined]
    for r in runs:
        run = client.get(f"/api/runs/{r['id']}").json()
        assert run["trades"] and run["metrics"]["total_return"] is not None
        eq = client.get(f"/api/runs/{r['id']}/equity", params={"max_points": 200}).json()
        assert eq["points"] > 200 >= len(eq["ts"]) - 2
        assert min(eq["drawdown"]) <= 0
        c = client.get(
            "/api/candles",
            params={
                "symbol": run["symbol"],
                "tf": run["timeframe"],
                "start": run["start_ts"],
                "end": run["end_ts"],
                "max_bars": 500,
            },
        ).json()
        assert len(c["ts"]) <= 500 and c["merged"] >= 1
    assert client.get("/api/runs/nope").status_code == 404


def test_sweep_data_and_misc(client: TestClient) -> None:
    sw = client.get("/api/sweeps").json()
    d = client.get(f"/api/sweeps/{sw[0]['id']}").json()
    assert d["varying"] == ["fast", "slow"] and len(d["points"]) == 6
    assert d["ranges"]["fast"]["low"] == 5
    data = client.get("/api/data").json()
    assert data[0]["rows"] == 2000 and data[0]["gaps"] == 0
    assert {s["name"] for s in client.get("/api/strategies").json()} >= {"ma_cross"}
    assert client.get("/api/health").json()["runs"] == 1
    assert client.get("/api/candles", params={"symbol": "X", "tf": "1h"}).status_code == 404
    assert client.get("/api/candles", params={"symbol": "X", "tf": "7h"}).status_code == 400


def test_downsampling_keeps_extremes() -> None:
    x = np.sin(np.linspace(0, 30, 10_000))
    x[1234] = -5
    idx = downsample_minmax(x, 100)
    assert len(idx) <= 102 and 1234 in idx and idx[0] == 0 and idx[-1] == 9999
    df = random_walk(1000)
    out, k = resample_candles(df, 300)
    assert k == 4 and len(out) == 250
    assert out["high"].iloc[0] == df["high"].iloc[:4].max()
    assert out["close"].iloc[-1] == df["close"].iloc[-1]


def test_version_detail_includes_robustness(client: TestClient, tmp_path: Path) -> None:
    vid = client.get("/api/versions").json()[0]["id"]
    assert client.get(f"/api/versions/{vid}").json()["robustness"] is None
    reg = Registry(tmp_path / "reg.db")
    reg.save_robustness(
        vid,
        {
            "version_id": vid,
            "scorecards": {"BTCUSDT": {"symbol": "BTCUSDT", "quarters": [], "checks": []}},
            "checks": [{"name": "deflated Sharpe", "passed": True, "value": 0.95}],
        },
    )
    reg.close()
    rob = client.get(f"/api/versions/{vid}").json()["robustness"]
    assert "BTCUSDT" in rob["scorecards"] and rob["checks"]
