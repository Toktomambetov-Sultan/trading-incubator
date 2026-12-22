from pathlib import Path

import pytest
from typer.testing import CliRunner

from incubator import cli
from incubator.core.timeframes import Timeframe
from incubator.data import downloader
from tests.fakes import FakeMarket, synthetic_candles

T0 = 1_640_995_200_000


@pytest.fixture
def market(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[FakeMarket, Path]:
    m = FakeMarket()
    m.add_klines("BTCUSDT", Timeframe.H1, synthetic_candles(T0, 300, Timeframe.H1))
    m.instruments["BTCUSDT"] = {
        "symbol": "BTCUSDT",
        "priceFilter": {"tickSize": "0.10"},
        "lotSizeFilter": {"qtyStep": "0.001", "minOrderQty": "0.001", "minNotionalValue": "5"},
    }
    monkeypatch.setattr(cli, "client_factory", lambda cfg: m)
    monkeypatch.setattr(downloader, "now_ms", lambda: T0 + 300 * Timeframe.H1.ms)
    cfg = tmp_path / "c.yaml"
    cfg.write_text(
        f"data:\n  dir: {(tmp_path / 'data').as_posix()}\n  funding: false\n"
        f"logging:\n  dir: {(tmp_path / 'logs').as_posix()}\n"
    )
    return m, cfg


def test_fetch_and_status(market: tuple[FakeMarket, Path]) -> None:
    _, cfg = market
    runner = CliRunner()
    args = ["data", "fetch", "-s", "btcusdt", "--tf", "1h", "--since", "2022-01-01", "-c", str(cfg)]
    r = runner.invoke(cli.app, args)
    assert r.exit_code == 0, r.output
    assert "+300 new, 300 total" in r.output and "0 gaps" in r.output

    r = runner.invoke(cli.app, args)
    assert "+0 new, 300 total" in r.output

    r = runner.invoke(cli.app, ["data", "status", "-c", str(cfg)])
    assert r.exit_code == 0
    assert "linear/BTCUSDT/1h" in r.output and "300" in r.output


def test_unknown_symbol_exits_nonzero(market: tuple[FakeMarket, Path]) -> None:
    _, cfg = market
    r = CliRunner().invoke(cli.app, ["data", "fetch", "-s", "NOPE", "--tf", "1h", "-c", str(cfg)])
    assert r.exit_code == 1


def test_backtest_command(market: tuple[FakeMarket, Path], tmp_path: Path) -> None:
    _, cfg = market
    runner = CliRunner()
    assert (
        runner.invoke(
            cli.app, ["data", "fetch", "-s", "BTCUSDT", "-t", "1h", "-c", str(cfg)]
        ).exit_code
        == 0
    )
    out = tmp_path / "r.json"
    r = runner.invoke(
        cli.app,
        [
            "backtest",
            "ma_cross",
            "-s",
            "BTCUSDT",
            "-t",
            "1h",
            "-p",
            "fast=5",
            "-p",
            "slow=20",
            "--out",
            str(out),
            "-c",
            str(cfg),
        ],
    )
    assert r.exit_code == 0, r.output
    assert "total_return" in r.output and "sharpe" in r.output
    assert '"strategy": "ma_cross"' in out.read_text()

    r = runner.invoke(cli.app, ["backtest", "ma_cross", "-p", "fast=1", "-c", str(cfg)])
    assert r.exit_code == 1 and "fast" in r.output
    r = runner.invoke(cli.app, ["backtest", "nope", "-c", str(cfg)])
    assert r.exit_code == 1 and "unknown strategy" in r.output
    assert "ma_cross" in runner.invoke(cli.app, ["strategies"]).output
