"""Accounting invariants on random data, for every shipped strategy."""

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from incubator.backtest.config import BacktestConfig
from incubator.backtest.engine import run_backtest
from incubator.core.timeframes import Timeframe
from incubator.sdk.discovery import discover_strategies
from tests.helpers import instrument, random_walk

SMALL = {
    "ma_cross": {"fast": 5, "slow": 20},
    "rsi_reversion": {},
    "donchian_breakout": {"entry": 20, "exit": 10},
    "day_breakout": {"trend_ema": 50, "range_hours": 4},
    "trend_pullback": {"fast_ema": 10, "slow_ema": 50},
}


@pytest.mark.parametrize("name", sorted(discover_strategies()))
@settings(max_examples=8, deadline=None)
@given(seed=st.integers(0, 10_000), leverage=st.sampled_from([1.0, 3.0]))
def test_equity_equals_capital_plus_trade_pnl(name: str, seed: int, leverage: float) -> None:
    cls = discover_strategies()[name]
    cfg = BacktestConfig(leverage=leverage)
    r = run_backtest(
        cls(SMALL[name]),
        random_walk(600, seed=seed),
        symbol="BTCUSDT",
        timeframe=Timeframe.H1,
        instrument=instrument(),
        cfg=cfg,
    ).result
    total = sum(t.net_pnl for t in r.trades)
    assert r.equity[-1] == pytest.approx(cfg.initial_capital + total, abs=1e-6)
    for t in r.trades:
        assert t.net_pnl == pytest.approx(t.gross_pnl - t.fees + t.funding)
        assert t.exit_ts >= t.entry_ts and t.fees >= 0
    # Fills never happen on the bar that decided them: first fill is after warmup.
    if r.fills:
        assert r.fills[0].ts > r.start_ts
