"""Hand-calculated 3-trade scenario: the engine must match the arithmetic to the cent.

Settings: capital 10,000 USDT, tick 0.1, slippage 1 tick (0.1) on taker fills,
taker fee 0.055%, maker fee 0.02%, leverage 1, funding 0.01% at 08:00 UTC.

Bars (1h, bar 0 = 2022-01-01 00:00 UTC)   open   high   low    close
  0                                        100    101    99     100
  1  decide: buy 10 at market              100    102    99     101
  2  -> fills at open 102 + 0.1 = 102.1    102    104    101    103
  3                                        103    105    102    104
  4  decide: sell 10 at market             104    106    103    105
  5  -> fills at 106 - 0.1 = 105.9          106    107    104    105
     decide: sell 5 at market, SL 108
  6  -> short fills at 105 - 0.1 = 104.9   105    106    104    105.5
  7                                        105.5  106    105    105.8
  8  08:00 funding on -5 at open 106;      106    109    105.5  108.5
     bullish bar, path O-L-H-C: SL 108 hit on the way up -> 108 + 0.1 = 108.1
     decide: buy limit 4 @ 107, TP 110
  9  bearish, path O-H-L-C: low 106.5     108.5  109    106.5  107.5
     touches 107 -> maker fill at 107.0
 10  bullish, path O-L-H-C: high 111      107.5  111    107    110.5
     reaches TP 110 -> 110 - 0.1 = 109.9
 11                                        110.5  111    110    110.5

Trade 1 (long 10):  gross (105.9 - 102.1) * 10           = 38.00000
                    fees 102.1*10*0.00055 + 105.9*10*0.00055 = 0.56155 + 0.58245
                    net                                    = 36.85600
Trade 2 (short 5):  gross (104.9 - 108.1) * 5            = -16.00000
                    fees 104.9*5*0.00055 + 108.1*5*0.00055 = 0.288475 + 0.297275
                    funding received 5 * 106 * 0.0001      = 0.05300
                    net                                    = -16.53275
Trade 3 (long 4):   gross (109.9 - 107.0) * 4            = 11.60000
                    fees 107*4*0.0002 + 109.9*4*0.00055    = 0.08560 + 0.24178
                    net                                    = 11.27262
Final equity = 10,000 + 36.856 - 16.53275 + 11.27262        = 10,031.59587
"""

import pandas as pd
import pytest

from incubator.backtest.config import BacktestConfig
from incubator.backtest.engine import run_backtest
from incubator.core.models import OrderIntent
from incubator.core.timeframes import Timeframe
from tests.helpers import T0, Script, frame, instrument

BARS = [
    (100, 101, 99, 100),
    (100, 102, 99, 101),
    (102, 104, 101, 103),
    (103, 105, 102, 104),
    (104, 106, 103, 105),
    (106, 107, 104, 105),
    (105, 106, 104, 105.5),
    (105.5, 106, 105, 105.8),
    (106, 109, 105.5, 108.5),
    (108.5, 109, 106.5, 107.5),
    (107.5, 111, 107, 110.5),
    (110.5, 111, 110, 110.5),
]

SCHEDULE = {
    1: [OrderIntent(side="buy", qty=10)],
    4: [OrderIntent(side="sell", qty=10)],
    5: [OrderIntent(side="sell", qty=5, stop_loss=108.0)],
    8: [OrderIntent(side="buy", qty=4, type="limit", price=107.0, take_profit=110.0)],
}

FUNDING = pd.DataFrame({"ts": [T0 + 8 * 3_600_000], "rate": [0.0001]})


def run() -> object:
    return run_backtest(
        Script(SCHEDULE),
        frame(BARS),
        symbol="BTCUSDT",
        timeframe=Timeframe.H1,
        instrument=instrument(),
        cfg=BacktestConfig(initial_capital=10_000),
        funding=FUNDING,
    ).result


def test_three_trades_match_hand_calculation_to_the_cent() -> None:
    r = run()
    t1, t2, t3 = r.trades  # type: ignore[attr-defined]

    assert (t1.side, t1.entry_price, t1.exit_price) == ("long", 102.1, 105.9)
    assert round(t1.fees, 5) == 1.144 and round(t1.net_pnl, 2) == 36.86

    assert (t2.side, t2.entry_price, t2.exit_price, t2.exit_reason) == (
        "short",
        104.9,
        108.1,
        "stop_loss",
    )
    assert round(t2.funding, 5) == 0.053
    assert round(t2.net_pnl, 5) == -16.53275

    assert (t3.side, t3.entry_price, t3.exit_price, t3.exit_reason) == (
        "long",
        107.0,
        109.9,
        "take_profit",
    )
    assert round(t3.fees, 5) == round(0.0856 + 0.24178, 5)
    assert round(t3.net_pnl, 5) == 11.27262

    final = r.equity[-1]  # type: ignore[attr-defined]
    assert round(final, 2) == 10_031.60
    assert final == pytest.approx(10_031.59587, abs=1e-6)
    assert r.metrics["trades"] == 3  # type: ignore[attr-defined]


def test_fill_details() -> None:
    r = run()
    fills = r.fills  # type: ignore[attr-defined]
    assert [(f.side, f.price, f.liquidity, f.reason) for f in fills] == [
        ("buy", 102.1, "taker", "order"),
        ("sell", 105.9, "taker", "order"),
        ("sell", 104.9, "taker", "order"),
        ("buy", 108.1, "taker", "stop_loss"),
        ("buy", 107.0, "maker", "order"),
        ("sell", 109.9, "taker", "take_profit"),
    ]
    # Orders decided on bar t fill on bar t+1 or later, never on bar t.
    assert [f.ts for f in fills][:3] == [T0 + 2 * 3_600_000, T0 + 5 * 3_600_000, T0 + 6 * 3_600_000]
