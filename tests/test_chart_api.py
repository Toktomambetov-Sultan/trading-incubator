"""Chart workspace API: candles at any display timeframe, windowed for lazy
loading, and a run's strategy indicators."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from incubator.backtest.config import BacktestConfig
from incubator.core.config import AppConfig, DataConfig, RegistryConfig
from incubator.core.models import DatasetKey
from incubator.core.timeframes import Timeframe
from incubator.dashboard.api import create_app
from incubator.dashboard.chart import (
    DISPLAY_TIMEFRAMES,
    bucket_start,
    pick_base,
    resample_time,
)
from incubator.data.store import MarketStore
from incubator.evaluation.market import Market
from incubator.evaluation.sweep import run_one
from incubator.registry.repo import Registry
from incubator.strategies.ma_cross import MaCross
from tests.helpers import T0, instrument, random_walk

DAY = 86_400_000
WEEK = 7 * DAY
MONDAY = 1_640_563_200_000  # 2021-12-27T00:00Z, the Monday before T0 (a Saturday)


def test_display_timeframes_cover_minute_to_week() -> None:
    assert list(DISPLAY_TIMEFRAMES) == ["1m", "5m", "15m", "30m", "1h", "2h", "4h", "1d", "1w"]


def test_weeks_start_on_monday_utc_and_days_at_midnight() -> None:
    ts = np.array([T0, T0 + 2 * DAY + 5, MONDAY - 1])
    assert bucket_start(ts, "1w").tolist() == [MONDAY, MONDAY + WEEK, MONDAY - WEEK]
    assert bucket_start(np.array([T0 + 3_600_000 * 5]), "1d").tolist() == [T0]
    assert bucket_start(np.array([T0 + 61 * 60_000]), "15m").tolist() == [T0 + 60 * 60_000]


def test_pick_base_takes_the_coarsest_stored_frame_that_divides_the_target() -> None:
    stored = ["1m", "15m", "1h"]
    assert pick_base(stored, "4h") == "1h"
    assert pick_base(stored, "30m") == "15m"
    assert pick_base(stored, "5m") == "1m"
    assert pick_base(stored, "1w") == "1h"
    assert pick_base(["15m", "1h"], "5m") is None


def test_resample_time_aggregates_ohlcv_per_bucket() -> None:
    df = pd.DataFrame(
        {
            "ts": T0 + np.arange(8) * 3_600_000,
            "open": [1.0, 2, 3, 4, 5, 6, 7, 8],
            "high": [2.0, 9, 4, 5, 6, 7, 8, 9],
            "low": [0.5, 1, 2, 3, 4, 0.1, 6, 7],
            "close": [2.0, 3, 4, 5, 6, 7, 8, 9],
            "volume": [1.0] * 8,
        }
    )
    out = resample_time(df, "4h")
    assert out["ts"].tolist() == [T0, T0 + 4 * 3_600_000]
    assert out["open"].tolist() == [1, 5]
    assert out["high"].tolist() == [9, 9]
    assert out["low"].tolist() == [0.5, 0.1]
    assert out["close"].tolist() == [5, 9]
    assert out["volume"].tolist() == [4, 4]


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    df = random_walk(24 * 40, seed=7)  # 40 days of 1h bars
    store = MarketStore(tmp_path / "data")
    store.append_candles(
        DatasetKey(category="linear", symbol="BTCUSDT", timeframe=Timeframe.H1), df
    )
    store.save_instrument(instrument())
    reg = Registry(tmp_path / "reg.db")
    m = Market("BTCUSDT", Timeframe.H1, df, instrument())
    res = run_one(MaCross, {"fast": 5, "slow": 30}, m, BacktestConfig())
    v = reg.get_or_create_version(
        strategy="ma_cross",
        version="1",
        source_hash=MaCross.source_hash(),
        params=res.params,
        symbol="BTCUSDT",
        timeframe="1h",
    )
    reg.save_run(res, v.id, purpose="full:BTCUSDT")
    reg.close()
    cfg = AppConfig(
        data=DataConfig(dir=tmp_path / "data"), registry=RegistryConfig(path=tmp_path / "reg.db")
    )
    c = TestClient(create_app(cfg, serve_web=False))
    c.run_id = res.run_id  # type: ignore[attr-defined]
    c.df = df  # type: ignore[attr-defined]
    return c


def test_chart_candles_resample_and_include_volume(client: TestClient) -> None:
    r = client.get("/api/chart/candles", params={"symbol": "btcusdt", "tf": "4h"}).json()
    assert r["timeframe"] == "4h" and r["base"] == "1h" and r["bar_ms"] == 4 * 3_600_000
    assert len(r["ts"]) == 40 * 6
    assert np.all(np.diff(r["ts"]) == 4 * 3_600_000)
    df = client.df  # type: ignore[attr-defined]
    assert r["volume"][0] == pytest.approx(df["volume"][:4].sum())
    assert r["has_more"] is False
    w = client.get("/api/chart/candles", params={"symbol": "BTCUSDT", "tf": "1w"}).json()
    assert w["ts"][0] == MONDAY and all((t - MONDAY) % WEEK == 0 for t in w["ts"])


def test_chart_candles_window_ends_at_end_and_reports_more(client: TestClient) -> None:
    df = client.df  # type: ignore[attr-defined]
    end = int(df["ts"].iloc[500])
    r = client.get(
        "/api/chart/candles", params={"symbol": "BTCUSDT", "tf": "1h", "end": end, "limit": 100}
    ).json()
    assert len(r["ts"]) == 100 and r["ts"][-1] == end and r["has_more"] is True
    # the next page, before the first bar, joins without overlap
    r2 = client.get(
        "/api/chart/candles",
        params={"symbol": "BTCUSDT", "tf": "1h", "end": r["ts"][0] - 1, "limit": 1000},
    ).json()
    assert r2["ts"][-1] == r["ts"][0] - 3_600_000 and r2["ts"][0] == int(df["ts"].iloc[0])
    assert r2["has_more"] is False


def test_chart_candles_errors(client: TestClient) -> None:
    get = client.get
    assert get("/api/chart/candles", params={"symbol": "BTCUSDT", "tf": "3h"}).status_code == 400
    # nothing stored that fine
    assert get("/api/chart/candles", params={"symbol": "BTCUSDT", "tf": "1m"}).status_code == 404
    assert get("/api/chart/candles", params={"symbol": "XRPUSDT", "tf": "1h"}).status_code == 404


def test_chart_symbols_list_display_frames_that_can_be_built(client: TestClient) -> None:
    s = client.get("/api/chart/symbols").json()
    assert s == [{"symbol": "BTCUSDT", "stored": ["1h"], "frames": ["1h", "2h", "4h", "1d", "1w"]}]


def test_run_indicators_follow_the_strategy_params(client: TestClient) -> None:
    run_id = client.run_id  # type: ignore[attr-defined]
    df = client.df  # type: ignore[attr-defined]
    start, end = int(df["ts"].iloc[100]), int(df["ts"].iloc[199])
    r = client.get(f"/api/runs/{run_id}/indicators", params={"start": start, "end": end}).json()
    assert r["timeframe"] == "1h" and r["ts"][0] == start and r["ts"][-1] == end
    by_name = {s["name"]: s for s in r["series"]}
    assert set(by_name) == {"fast", "slow", "atr"}
    assert by_name["fast"]["overlay"] and by_name["slow"]["overlay"]
    assert not by_name["atr"]["overlay"]
    # warmup is loaded before start, so the first value is already defined
    expect = df["close"].rolling(30).mean().iloc[100:200].round(8).tolist()
    assert by_name["slow"]["values"] == pytest.approx(expect)
    assert client.get("/api/runs/nope/indicators").status_code == 404


def test_run_indicators_on_a_coarser_chart_keep_each_buckets_last_value(
    client: TestClient,
) -> None:
    run_id = client.run_id  # type: ignore[attr-defined]
    df = client.df  # type: ignore[attr-defined]
    start, end = int(df["ts"].iloc[96]), int(df["ts"].iloc[96 + 47])  # two whole days
    fine = client.get(f"/api/runs/{run_id}/indicators", params={"start": start, "end": end})
    coarse = client.get(
        f"/api/runs/{run_id}/indicators", params={"start": start, "end": end, "tf": "1d"}
    )
    f, c = fine.json(), coarse.json()
    assert c["ts"] == [start, start + DAY]
    slow_f = next(s for s in f["series"] if s["name"] == "slow")["values"]
    slow_c = next(s for s in c["series"] if s["name"] == "slow")["values"]
    assert slow_c == [slow_f[23], slow_f[47]]
    # a finer chart frame changes nothing: the client steps the values
    same = client.get(
        f"/api/runs/{run_id}/indicators", params={"start": start, "end": end, "tf": "5m"}
    ).json()
    assert same["ts"] == f["ts"]
    bad = client.get(f"/api/runs/{run_id}/indicators", params={"tf": "3h"})
    assert bad.status_code == 400


def test_run_indicators_past_the_data_are_empty_not_an_error(client: TestClient) -> None:
    run_id = client.run_id  # type: ignore[attr-defined]
    df = client.df  # type: ignore[attr-defined]
    after = int(df["ts"].iloc[-1]) + 10 * DAY
    for tf in (None, "1d"):
        params: dict[str, int | str] = {"start": after, "end": after + DAY}
        if tf:
            params["tf"] = tf
        r = client.get(f"/api/runs/{run_id}/indicators", params=params)
        assert r.status_code == 200, r.text
        assert r.json()["ts"] == []
