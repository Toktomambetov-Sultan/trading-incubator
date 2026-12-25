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
        f"registry:\n  path: {(tmp_path / 'registry.db').as_posix()}\n"
        "evaluation:\n  workers: 1\n  min_trades: 1\n  holdout_fraction: 0.2\n"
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


def test_sweep_promote_and_report(market: tuple[FakeMarket, Path], tmp_path: Path) -> None:
    _, cfg = market
    runner = CliRunner()
    c = ["-c", str(cfg)]
    assert runner.invoke(cli.app, ["data", "fetch", "-s", "BTCUSDT", "-t", "1h", *c]).exit_code == 0

    r = runner.invoke(
        cli.app,
        [
            "sweep",
            "ma_cross",
            "-s",
            "BTCUSDT",
            "-t",
            "1h",
            "--method",
            "grid",
            "--points",
            "2",
            "-r",
            "fast=5:10",
            "-r",
            "slow=20:40",
            *c,
        ],
    )
    assert r.exit_code == 0, r.output
    assert "4 parameter sets" in r.output and "sweep #1: 4 runs" in r.output

    # the backtest is stored, then promote refuses it and says which gate checks failed
    r = runner.invoke(cli.app, ["backtest", "ma_cross", "-p", "fast=5", "-p", "slow=20", *c])
    assert r.exit_code == 0 and "under version #1" in r.output, r.output
    r = runner.invoke(cli.app, ["promote", "1", *c])
    assert r.exit_code == 2, r.output
    assert "G1 FAILED" in r.output and "[FAIL] trades" in r.output
    assert "not promoted: G1 failed on trades" in r.output

    r = runner.invoke(cli.app, ["report", *c])
    assert r.exit_code == 0 and "backtest" in r.output and "ma_cross v1" in r.output
    r = runner.invoke(cli.app, ["report", "1", *c])
    assert "gate checks:" in r.output and "g1" in r.output and "manual" in r.output
    r = runner.invoke(cli.app, ["retire", "1", *c])
    assert "is now retired" in r.output
    assert runner.invoke(cli.app, ["promote", "1", *c]).exit_code == 1
    assert runner.invoke(cli.app, ["promote", "99", *c]).exit_code == 1


def test_robustness_command_prints_and_does_not_promote(
    market: tuple[FakeMarket, Path],
) -> None:
    _, cfg = market
    runner = CliRunner()
    c = ["-c", str(cfg)]
    assert runner.invoke(cli.app, ["data", "fetch", "-s", "BTCUSDT", "-t", "1h", *c]).exit_code == 0
    r = runner.invoke(cli.app, ["backtest", "ma_cross", "-p", "fast=5", "-p", "slow=20", *c])
    assert r.exit_code == 0, r.output
    r = runner.invoke(cli.app, ["robustness", "1", *c])
    assert r.exit_code in (0, 2), r.output
    assert "profitable quarters" in r.output and "deflated Sharpe" in r.output
    assert "Monte Carlo" in r.output
    assert "calendar months (all years)" in r.output and "top calendar month share" in r.output
    r = runner.invoke(cli.app, ["report", "1", *c])
    assert "backtest" in r.output  # stage unchanged
