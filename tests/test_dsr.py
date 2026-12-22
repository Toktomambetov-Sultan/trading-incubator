"""Deflated Sharpe ratio (Bailey & Lopez de Prado, 2014) and sweep trial lookup."""

from __future__ import annotations

import math
from pathlib import Path
from statistics import NormalDist

import pytest

from incubator.evaluation.dsr import deflated_sharpe
from incubator.registry.repo import Registry, SweepPoint


def test_single_trial_is_probabilistic_sharpe() -> None:
    sr, n, skew, kurt = 0.08, 500, -0.5, 5.0
    psr = NormalDist().cdf(
        sr * math.sqrt(n - 1) / math.sqrt(1 - skew * sr + (kurt - 1) / 4 * sr**2)
    )
    assert deflated_sharpe(sr, n, skew, kurt, 1, 0.01) == pytest.approx(psr)


def test_more_trials_lower_dsr() -> None:
    assert deflated_sharpe(0.1, 1000, 0, 3, 100, 0.002) < deflated_sharpe(
        0.1, 1000, 0, 3, 10, 0.002
    )


def test_paper_example() -> None:
    # Annualised SR 2.5 on 1250 daily observations, skew -3, kurtosis 10, N=100
    # trials, variance of annualised trial SRs 0.5 -> DSR ~= 0.9004.
    got = deflated_sharpe(2.5 / 250**0.5, 1250, -3, 10, 100, 0.5 / 250)
    assert got == pytest.approx(0.9004, abs=0.001)


def _sweep(reg: Registry, symbol: str, sharpes: list[float | None], error: bool = False) -> None:
    pts = [
        SweepPoint(params={"x": i}, metrics={"sharpe": s}, error="boom" if error else None)
        for i, s in enumerate(sharpes)
    ]
    reg.save_sweep(
        {
            "strategy": "ma_cross",
            "version": "1",
            "source_hash": "h",
            "symbol": symbol,
            "timeframe": "1h",
            "start_ts": 0,
            "end_ts": 1,
            "method": "random",
            "objective": "sharpe",
            "config": {},
            "seconds": 0.0,
        },
        pts,
    )


def test_sweep_sharpes_reads_matching_points(tmp_path: Path) -> None:
    reg = Registry(tmp_path / "r.db")
    _sweep(reg, "BTCUSDT", [1.0, None, 0.5])
    _sweep(reg, "BTCUSDT", [2.0])
    _sweep(reg, "BTCUSDT", [9.0], error=True)
    _sweep(reg, "ETHUSDT", [3.0])
    assert sorted(reg.sweep_sharpes("ma_cross", "BTCUSDT", "1h")) == [0.5, 1.0, 2.0]
    assert reg.sweep_sharpes("ma_cross", "BTCUSDT", "15m") == []
