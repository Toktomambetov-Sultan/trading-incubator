"""No look-ahead: every shipped strategy passes, cheating strategies fail."""

import math

import pandas as pd
import pytest

from incubator.backtest.engine import LookAheadError, run_backtest
from incubator.backtest.lookahead import find_lookahead
from incubator.core.models import Bar, Intent
from incubator.core.timeframes import Timeframe
from incubator.sdk.context import Context
from incubator.sdk.discovery import discover_strategies
from incubator.sdk.strategy import IndicatorValues, Params, Strategy
from tests.helpers import instrument, random_walk

DATA = random_walk(1500, seed=7)
KW = {"symbol": "BTCUSDT", "timeframe": Timeframe.H1, "instrument": instrument()}


class NoParams(Params):
    pass


class FutureIndicatorCheat(Strategy[NoParams]):
    """Buys when the next close is higher: computes an indicator with shift(-1)."""

    name = "cheat_indicator"
    params_model = NoParams

    def indicators(self, data: pd.DataFrame) -> dict[str, IndicatorValues]:
        return {"next_ret": data["close"].shift(-1) / data["close"] - 1}

    def on_bar(self, bar: Bar, ctx: Context) -> list[Intent]:
        r = ctx.ind("next_ret")
        if math.isnan(r):
            return []
        return ctx.target_position(0.01 if r > 0 else 0)


class PrivateDataCheat(Strategy[NoParams]):
    """Peeks at the engine's full close array through a private attribute."""

    name = "cheat_private"
    params_model = NoParams

    def on_bar(self, bar: Bar, ctx: Context) -> list[Intent]:
        i = ctx.bar_index
        future = ctx._c  # not allowed: full series
        if i + 1 >= len(future):
            return []
        return ctx.target_position(0.01 if future[i + 1] > future[i] else 0)


def test_engine_refuses_non_causal_indicator() -> None:
    with pytest.raises(LookAheadError, match="next_ret"):
        run_backtest(FutureIndicatorCheat(), DATA, **KW)


def test_truncation_check_catches_private_peeking() -> None:
    problems = find_lookahead(PrivateDataCheat, DATA, **KW)
    assert problems, "a strategy that reads future bars must be detected"


@pytest.mark.parametrize("name", sorted(discover_strategies()))
def test_shipped_strategies_have_no_lookahead(name: str) -> None:
    cls = discover_strategies()[name]
    small = {
        "ma_cross": {"fast": 5, "slow": 20},
        "rsi_reversion": {},
        "donchian_breakout": {"entry": 20, "exit": 10},
    }.get(name, {})
    out = run_backtest(cls(small), DATA, **KW)
    assert out.result.metrics["trades"] and out.result.metrics["trades"] > 3, "test needs trades"
    assert find_lookahead(lambda: cls(small), DATA, **KW) == []
