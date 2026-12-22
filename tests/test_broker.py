"""SimBroker rules not covered by the 3-trade scenario."""

import pandas as pd
import pytest

from incubator.backtest.config import BacktestConfig
from incubator.backtest.engine import funding_events, run_backtest
from incubator.core.models import CancelIntent, OrderIntent, StopsIntent
from incubator.core.timeframes import Timeframe
from tests.helpers import T0, Script, frame, instrument

FLAT = (100.0, 101.0, 99.0, 100.0)
NOFEE = BacktestConfig(taker_fee=0, maker_fee=0, slippage_ticks=0, funding=False)


def bt(bars, schedule, cfg=NOFEE, **kw):  # type: ignore[no-untyped-def]
    return run_backtest(
        Script(schedule),
        frame(bars),
        symbol="BTCUSDT",
        timeframe=Timeframe.H1,
        instrument=kw.pop("inst", instrument()),
        cfg=cfg,
        **kw,
    ).result


def test_flip_long_to_short_in_one_order() -> None:
    bars = [FLAT, FLAT, (100, 101, 99, 100), (110, 111, 109, 110), FLAT]
    r = bt(bars, {0: [OrderIntent(side="buy", qty=1)], 2: [OrderIntent(side="sell", qty=2)]})
    t1, t2 = r.trades
    assert (t1.side, t1.entry_price, t1.exit_price, t1.gross_pnl) == ("long", 100, 110, 10)
    assert (t2.side, t2.entry_price, t2.exit_reason) == ("short", 110, "end")
    assert t2.gross_pnl == pytest.approx(10)  # closed at final close 100


def test_stop_and_tp_same_bar_assumes_path() -> None:
    # Long from 100 with SL 95 and TP 105; the next bar spans both.
    long = [OrderIntent(side="buy", qty=1, stop_loss=95, take_profit=105)]
    bearish = [FLAT, FLAT, (100, 106, 94, 99)]  # O-H-L-C: TP first
    bullish = [FLAT, FLAT, (100, 106, 94, 101)]  # O-L-H-C: SL first
    assert bt(bearish, {0: long}).trades[0].exit_reason == "take_profit"
    assert bt(bullish, {0: long}).trades[0].exit_reason == "stop_loss"


def test_gap_through_stop_fills_at_open() -> None:
    bars = [FLAT, FLAT, (90, 91, 88, 89)]
    r = bt(bars, {0: [OrderIntent(side="buy", qty=1, stop_loss=95)]})
    assert r.trades[0].exit_price == 90 and r.trades[0].exit_reason == "stop_loss"


def test_marketable_limit_is_taker_at_open() -> None:
    cfg = BacktestConfig(funding=False)
    r = bt(
        [FLAT, (100, 101, 99, 100), FLAT],
        {0: [OrderIntent(side="buy", qty=1, type="limit", price=105)]},
        cfg=cfg,
    )
    f = r.fills[0]
    assert (f.price, f.liquidity) == (100.1, "taker")


def test_limit_not_touched_then_cancelled() -> None:
    sched = {
        0: [OrderIntent(side="buy", qty=1, type="limit", price=90)],
        2: [CancelIntent()],
    }
    r = bt([FLAT, FLAT, FLAT, (95, 96, 85, 90), FLAT], sched)
    assert r.fills == [] and r.trades == []


def test_stops_intent_moves_stop() -> None:
    sched = {0: [OrderIntent(side="buy", qty=1, stop_loss=90)], 1: [StopsIntent(stop_loss=99.5)]}
    r = bt([FLAT, FLAT, FLAT, FLAT], sched)
    assert r.trades[0].exit_price == 99.5 and r.trades[0].exit_reason == "stop_loss"


def test_rounding_and_minimums_and_margin() -> None:
    inst = instrument(step="0.01", min_notional="5")
    sched = {
        0: [
            OrderIntent(side="buy", qty=0.019),  # rounds to 0.01 -> notional 1 < 5: rejected
            OrderIntent(side="buy", qty=150),  # 15,000 notional > 10,000 equity at 1x: rejected
            OrderIntent(side="buy", qty=50.019),  # rounds to 50.01 -> accepted
        ]
    }
    r = bt([FLAT, FLAT, FLAT], sched, inst=inst)
    assert [o.reject_reason for o in r.rejected_orders] == [
        "notional 1.00 below minimum",
        "insufficient margin",
    ]
    assert r.trades[0].qty == 50.01


def test_leverage_allows_bigger_position() -> None:
    cfg = NOFEE.model_copy(update={"leverage": 2})
    r = bt([FLAT, FLAT, FLAT], {0: [OrderIntent(side="buy", qty=150)]}, cfg=cfg)
    assert r.rejected_orders == [] and r.trades[0].qty == 150


def test_liquidation() -> None:
    cfg = NOFEE.model_copy(update={"leverage": 10})
    # 900 BTC-units at 100 = 90,000 notional on 10,000 equity; a fall to ~89.4 liquidates.
    bars = [FLAT, FLAT, (100, 100, 80, 85), FLAT]
    r = bt(bars, {0: [OrderIntent(side="buy", qty=900)]}, cfg=cfg)
    t = r.trades[0]
    assert t.exit_reason == "liquidation"
    assert 89 < t.exit_price < 90
    assert r.equity[-1] == pytest.approx(10_000 + t.net_pnl)


def test_reduce_only_never_opens() -> None:
    r = bt([FLAT, FLAT, FLAT], {0: [OrderIntent(side="sell", qty=1, reduce_only=True)]})
    assert r.fills == []


def test_fees_doubled() -> None:
    sched = {0: [OrderIntent(side="buy", qty=1)], 1: [OrderIntent(side="sell", qty=1)]}
    base = bt([FLAT] * 4, sched, cfg=BacktestConfig(funding=False))
    dbl = bt([FLAT] * 4, sched, cfg=BacktestConfig(funding=False, fee_multiplier=2))
    assert dbl.trades[0].fees == pytest.approx(2 * base.trades[0].fees)


def test_fallback_funding_times() -> None:
    import numpy as np

    ts = T0 + np.arange(25) * 3_600_000
    times, rates = funding_events(ts, None, BacktestConfig())
    hours = [(t - T0) // 3_600_000 for t in times]
    assert hours == [8, 16, 24] and (rates == 0.0001).all()
    stored = pd.DataFrame({"ts": [T0 + 4 * 3_600_000], "rate": [0.0003]})
    times, rates = funding_events(ts, stored, BacktestConfig())
    assert list(times) == [T0 + 4 * 3_600_000] and list(rates) == [0.0003]


def test_long_pays_positive_funding() -> None:
    funding = pd.DataFrame({"ts": [T0 + 2 * 3_600_000], "rate": [0.001]})
    cfg = NOFEE.model_copy(update={"funding": True})
    r = bt(
        [FLAT, FLAT, FLAT, FLAT], {0: [OrderIntent(side="buy", qty=10)]}, cfg=cfg, funding=funding
    )
    assert r.trades[0].funding == pytest.approx(-10 * 100 * 0.001)


def test_entry_ts_set_on_open_kept_on_add_reset_on_flat_and_flip() -> None:
    seen: list[int] = []

    class Recorder(Script):
        def on_bar(self, bar, ctx):  # type: ignore[no-untyped-def]
            seen.append(ctx.position.entry_ts)
            return super().on_bar(bar, ctx)

    bars = [FLAT] * 9
    schedule = {
        0: [OrderIntent(side="buy", qty=1)],  # fills at bar 1
        2: [OrderIntent(side="buy", qty=1)],  # add at bar 3
        4: [OrderIntent(side="sell", qty=4)],  # flip at bar 5
        6: [OrderIntent(side="buy", qty=2)],  # flat at bar 7
    }
    run_backtest(
        Recorder(schedule),
        frame(bars),
        symbol="BTCUSDT",
        timeframe=Timeframe.H1,
        instrument=instrument(),
        cfg=NOFEE,
    )
    h = Timeframe.H1.ms
    assert seen[0] == 0
    assert seen[1] == seen[3] == seen[4] == T0 + 1 * h  # open at bar 1, kept after add
    assert seen[5] == seen[6] == T0 + 5 * h  # flip resets it
    assert seen[7] == seen[8] == 0  # flat
