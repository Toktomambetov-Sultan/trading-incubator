"""Parameter neighbours, Monte Carlo drawdown and trade returns."""

from __future__ import annotations

import pytest

from incubator.core.models import Trade
from incubator.evaluation.robustness import mc_drawdowns, neighbours, trade_returns
from incubator.evaluation.sweep import Dim

SPACE = {
    "fast": Dim("fast", 5, 100, 5, True),
    "stop": Dim("stop", 1.0, 3.0, None, False),
    "period": Dim("period", 2, 10, None, True),
}


def test_neighbours_step_clamp_int_and_bool() -> None:
    params = {"fast": 5, "stop": 2.0, "period": 6, "allow_short": True}
    got = neighbours(params, SPACE)
    changed = sorted((n["fast"], n["stop"], n["period"]) for n in got)
    assert changed == sorted(
        [
            (10, 2.0, 6),  # fast at its low bound: only the +1 step variant
            (5, 1.8, 6),  # no step: +-10% of the 2.0 range
            (5, 2.2, 6),
            (5, 2.0, 5),  # int without step: 10% of 8 rounds to 1
            (5, 2.0, 7),
        ]
    )
    assert all(n["allow_short"] is True for n in got)  # non-swept params untouched


def test_mc_drawdown_is_deterministic_and_ordered() -> None:
    rets = [0.02, -0.01, 0.03, -0.02] * 20
    a = mc_drawdowns(rets)
    assert a == mc_drawdowns(rets)
    assert 0 <= a[0] <= a[1] < 1
    assert mc_drawdowns(rets, seed=1) != a


def test_mc_no_trades() -> None:
    assert mc_drawdowns([]) == (0.0, 0.0)


def test_mc_all_losses_drawdown() -> None:
    med, p95 = mc_drawdowns([-0.1] * 5, samples=10)
    assert med == pytest.approx(1 - 0.9**5) and p95 == pytest.approx(1 - 0.9**5)


def _trade(entry_ts: int, net: float) -> Trade:
    return Trade(
        symbol="BTCUSDT",
        side="long",
        entry_ts=entry_ts,
        exit_ts=entry_ts + 10,
        qty=1,
        entry_price=100,
        exit_price=100,
        gross_pnl=net,
        fees=0,
        funding=0,
        net_pnl=net,
        exit_reason="order",
        bars_held=1,
    )


def test_trade_returns_use_equity_before_entry() -> None:
    ts, eq = [100, 200, 300], [1000.0, 1100.0, 1200.0]
    got = trade_returns([_trade(100, 50.0), _trade(300, 110.0)], ts, eq, 1000.0)
    assert got == pytest.approx([0.05, 0.1])
