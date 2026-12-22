"""Paper runner against the in-memory SimExchange: order flow, idempotency,
risk checks, reconciliation, kill switch and restart recovery."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any, ClassVar

import pandas as pd
import pytest

from incubator.core.alerts import Alerter
from incubator.core.config import AlertsConfig, AppConfig, RegistryConfig, RiskConfig
from incubator.core.models import Bar, Intent
from incubator.core.timeframes import Timeframe
from incubator.paper import runner as runner_mod
from incubator.paper.exchange import ExchangeError
from incubator.paper.ledger import Ledger
from incubator.paper.runner import PaperRunner, StartupError, offline_kill
from incubator.paper.sim_exchange import SimExchange
from incubator.paper.store import DeploymentInfo, PaperStore
from incubator.registry.repo import Registry, VersionInfo
from incubator.risk import kill as killsw
from incubator.risk.manager import RiskManager
from incubator.sdk.context import Context
from incubator.sdk.strategy import Params, Strategy, param
from tests.helpers import instrument

H = Timeframe.H1.ms
T0 = 1_767_225_600_000  # 2026-01-01 00:00 UTC
N_HIST = 300


class ProbeParams(Params):
    qty: float = param(0.1, low=0.001, high=10)
    stop_pct: float = param(0.05, low=0.0, high=0.5)  # 0 = no stop-loss (risk must reject)
    hold: int = param(2, low=1, high=100)


class Probe(Strategy[ProbeParams]):
    """Buys when flat, sells after `hold` bars. Deterministic, for runner tests."""

    name = "probe"
    params_model = ProbeParams
    calls: ClassVar[list[int]] = []

    @property
    def warmup_bars(self) -> int:
        return 5

    def on_bar(self, bar: Bar, ctx: Context) -> list[Intent]:
        Probe.calls.append(bar.ts)
        p = self.params
        if ctx.position.is_flat:
            sl = bar.close * (1 - p.stop_pct) if p.stop_pct > 0 else None
            return ctx.target_position(p.qty, stop_loss=sl, tag="entry")
        held = sum(1 for _ in ctx.open_orders()) == 0 and (bar.ts // H) % p.hold == 0
        return ctx.target_position(0, tag="exit") if held else []


def candles(n: int, start: int, price: float = 100.0) -> pd.DataFrame:
    rows = []
    for i in range(n):
        c = price + (i % 7) * 0.1
        rows.append(
            {
                "ts": start + i * H,
                "open": c,
                "high": c + 0.5,
                "low": c - 0.5,
                "close": c,
                "volume": 1.0,
                "turnover": c,
            }
        )
    return pd.DataFrame(rows).astype({"ts": "int64"})


class Clock:
    def __init__(self, ms: int) -> None:
        self.ms = ms

    def __call__(self) -> float:
        return self.ms / 1000


@pytest.fixture(autouse=True)
def _discover_probe(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(runner_mod, "get_strategy", lambda name: {"probe": Probe}[name])
    Probe.calls = []
    yield


@pytest.fixture
def env(tmp_path: Path) -> dict[str, Any]:
    cfg = AppConfig(registry=RegistryConfig(path=tmp_path / "reg.db"))
    cfg.paper.history_bars = 200
    cfg.risk = RiskConfig(max_position_pct=5.0, max_leverage=5.0)
    reg = Registry(cfg.registry.path)
    now = T0 + N_HIST * H + 5_000  # 5 s after the last candle closed
    ex = SimExchange(
        instruments={
            "BTCUSDT": instrument(),
            "ETHUSDT": instrument().model_copy(update={"symbol": "ETHUSDT"}),
        }
    )
    for s in ("BTCUSDT", "ETHUSDT"):
        ex.candles[(s, Timeframe.H1)] = candles(N_HIST, T0)
        ex.set_price(s, 100.0, now)
    return {"cfg": cfg, "reg": reg, "ex": ex, "clock": Clock(now)}


def paper_version(
    reg: Registry, symbol: str = "BTCUSDT", **params: Any
) -> tuple[VersionInfo, DeploymentInfo]:
    """A probe version in stage paper, deployed on `symbol`."""
    p = Probe(params).params.model_dump()
    v = reg.get_or_create_version(
        strategy="probe",
        version="1",
        source_hash=Probe.source_hash(),
        params=p,
        symbol=symbol,
        timeframe="1h",
    )
    v = reg.set_stage(v.id, "paper", "test")
    return v, PaperStore(reg).create_deployment(v.id, symbol)


def make_runner(env: dict[str, Any], ex: SimExchange | None = None) -> PaperRunner:
    return PaperRunner(
        env["cfg"],
        env["reg"],
        ex or env["ex"],
        Alerter(env["reg"], AlertsConfig()),
        clock=env["clock"],
    )


def bar(i: int, close: float = 100.0) -> dict[str, float]:
    return {
        "ts": float(T0 + i * H),
        "open": close,
        "high": close + 1,
        "low": close - 1,
        "close": close,
        "volume": 1.0,
        "turnover": close,
    }


async def feed(
    r: PaperRunner, ex: SimExchange, i: int, close: float = 100.0, symbol: str = "BTCUSDT"
) -> None:
    ex.set_price(symbol, close, T0 + (i + 1) * H)
    r.clock.ms = T0 + (i + 1) * H + 1000  # type: ignore[attr-defined]
    await r.on_bar(symbol, Timeframe.H1, bar(i, close))


def run(coro: Any) -> Any:
    return asyncio.run(coro)


# ---------- startup safety ----------


@pytest.mark.parametrize("attr,msg", [("read_only", "read-only"), ("can_withdraw", "withdrawal")])
def test_startup_refuses_unsafe_keys(env: dict[str, Any], attr: str, msg: str) -> None:
    paper_version(env["reg"])
    setattr(env["ex"], attr, True)
    with pytest.raises(StartupError, match=msg):
        run(make_runner(env).start())


def test_startup_needs_paper_deployments(env: dict[str, Any]) -> None:
    with pytest.raises(StartupError, match="paper deploy"):
        run(make_runner(env).start())
    v, _d = paper_version(env["reg"], qty=0.1)
    env["reg"].set_stage(v.id, "retired", "test")  # its deployment no longer runs
    with pytest.raises(StartupError, match="paper deploy"):
        run(make_runner(env).start())


def test_one_version_on_two_symbols_runs_two_slots_with_distinct_link_ids(
    env: dict[str, Any],
) -> None:
    reg, ex = env["reg"], env["ex"]
    v, d1 = paper_version(reg, "BTCUSDT", hold=50)
    d2 = PaperStore(reg).create_deployment(v.id, "ETHUSDT")
    r = make_runner(env)

    async def go() -> None:
        await r.start()
        await feed(r, ex, N_HIST, symbol="BTCUSDT")
        await feed(r, ex, N_HIST, symbol="ETHUSDT")

    run(go())
    assert set(r.slots) == {d1.id, d2.id}
    assert r.slots[d1.id].symbol == "BTCUSDT" and r.slots[d2.id].symbol == "ETHUSDT"
    assert ex.positions["BTCUSDT"].qty > 0 and ex.positions["ETHUSDT"].qty > 0
    store = PaperStore(reg)
    for d in (d1, d2):
        orders = store.orders(d.id)
        assert orders and all(o.link_id.startswith(f"i{d.id}-") for o in orders)
        assert store.fills(d.id) and r.slots[d.id].ledger.qty > 0
    runs = {store.load_strategy(d.id).run_id for d in (d1, d2)}  # type: ignore[union-attr]
    assert len(runs) == 2


def test_retire_stops_all_deployments_of_the_version(env: dict[str, Any]) -> None:
    reg, ex = env["reg"], env["ex"]
    env["cfg"].risk.max_drawdown = 0.001  # 1 USDT on 1000
    env["cfg"].risk.account_max_drawdown = 0.5
    v, d1 = paper_version(reg, "BTCUSDT", qty=1.0, stop_pct=0.4, hold=50)
    d2 = PaperStore(reg).create_deployment(v.id, "ETHUSDT")
    r = make_runner(env)

    async def go() -> None:
        await r.start()
        await feed(r, ex, N_HIST, 100.0, symbol="ETHUSDT")  # long 1 ETH, which is fine
        await feed(r, ex, N_HIST, 100.0, symbol="BTCUSDT")  # long 1 BTC @ 100
        await feed(r, ex, N_HIST + 1, 98.0, symbol="BTCUSDT")  # -2 USDT on BTC: retire

    run(go())
    assert reg.get_version(v.id).stage == "retired"  # type: ignore[union-attr]
    for d in (d1, d2):
        assert r.slots[d.id].state.status == "stopped"
        got = PaperStore(reg).get_deployment(d.id)
        assert got is not None and not got.active
    assert ex.positions["BTCUSDT"].qty == 0 and ex.positions["ETHUSDT"].qty == 0


# ---------- the order flow ----------


def test_bar_to_order_to_fill_to_trade(env: dict[str, Any]) -> None:
    reg, ex = env["reg"], env["ex"]
    _v, d = paper_version(reg, hold=1)
    r = make_runner(env)

    async def go() -> None:
        await r.start()
        await feed(r, ex, N_HIST, 100.0)  # flat -> buy 0.1 with a 5% stop
        slot = r.slots[d.id]
        assert slot.ledger.qty == pytest.approx(0.1)
        assert ex.positions["BTCUSDT"].sl == pytest.approx(95.0)
        await feed(r, ex, N_HIST + 1, 102.0)  # long -> exit
        assert slot.ledger.qty == 0

    run(go())
    st = PaperStore(reg).load_strategy(d.id)
    assert st is not None and st.status == "running"
    orders = PaperStore(reg).orders(d.id)
    assert [o.status for o in orders] == ["filled", "filled"]
    assert all(o.link_id.startswith(f"i{d.id}-") for o in orders)
    trades = reg.get_trades(st.run_id)
    assert len(trades) == 1 and trades[0].exit_reason == "order"
    assert trades[0].gross_pnl == pytest.approx(0.1 * 2.0)
    _ts, eq = reg.get_equity(st.run_id)
    assert len(eq) == 2 and eq[-1] == pytest.approx(1000 + trades[0].net_pnl)
    run_info = reg.get_run(st.run_id)
    assert run_info is not None and run_info.kind == "paper" and run_info.n_trades == 1


def test_risk_rejects_orders_without_stop_or_too_big(env: dict[str, Any]) -> None:
    reg, ex = env["reg"], env["ex"]
    _v, d = paper_version(reg, stop_pct=0.0)
    r = make_runner(env)

    async def go() -> None:
        await r.start()
        await feed(r, ex, N_HIST)

    run(go())
    assert "place_order" not in ex.calls
    (o,) = PaperStore(reg).orders(d.id)
    assert o.status == "rejected" and "stop-loss" in o.reason

    led = Ledger(symbol="BTCUSDT", capital=1000, qty_step=0.001, bar_ms=H)
    rm = RiskManager(RiskConfig(max_position_pct=1.0))
    from incubator.core.models import OrderIntent

    big = OrderIntent(side="buy", qty=11, stop_loss=90)
    assert "exceeds" in (rm.check_order(big, led, 100.0) or "")
    wrong = OrderIntent(side="buy", qty=1, stop_loss=110)
    assert "wrong side" in (rm.check_order(wrong, led, 100.0) or "")
    ok = OrderIntent(side="buy", qty=1, stop_loss=90)
    assert rm.check_order(ok, led, 100.0) is None
    for _ in range(10):
        rm.record_order()
    assert "orders in a minute" in (rm.check_order(ok, led, 100.0) or "")


# ---------- idempotency ----------


def test_lost_response_is_looked_up_not_resent(env: dict[str, Any]) -> None:
    reg, ex = env["reg"], env["ex"]
    _v, d = paper_version(reg)
    r = make_runner(env)

    async def go() -> None:
        await r.start()
        ex.lose_next_response = True  # placed, but the reply is lost
        await feed(r, ex, N_HIST)
        # the same bar again (WS + REST, or a restart): no second order
        r.slots[d.id].state.last_bar_ts = 0
        await feed(r, ex, N_HIST)

    run(go())
    assert ex.calls.count("place_order") == 1
    (o,) = PaperStore(reg).orders(d.id)
    assert o.status == "filled"
    assert r.slots[d.id].ledger.qty == pytest.approx(0.1)


def test_order_that_never_landed_is_marked_failed(env: dict[str, Any]) -> None:
    reg, ex = env["reg"], env["ex"]
    _v, d = paper_version(reg)
    r = make_runner(env)

    async def go() -> None:
        await r.start()
        ex.fail_calls["place_order"] = [ExchangeError("timeout", None, transient=True)]
        await feed(r, ex, N_HIST)

    run(go())
    (o,) = PaperStore(reg).orders(d.id)
    assert o.status == "failed" and ex.calls.count("place_order") == 1
    assert r.slots[d.id].ledger.qty == 0 and ex.positions["BTCUSDT"].qty == 0


def test_duplicate_link_id_means_already_placed(env: dict[str, Any]) -> None:
    reg, ex = env["reg"], env["ex"]
    _v, d = paper_version(reg)
    r = make_runner(env)

    async def go() -> None:
        await r.start()
        await feed(r, ex, N_HIST)
        # forget the local record (crash right after sending), replay the bar
        from sqlalchemy import delete

        from incubator.registry.db import PaperOrderRow

        with reg.session() as s:
            s.execute(delete(PaperOrderRow))
        r.slots[d.id].state.last_bar_ts = 0
        await feed(r, ex, N_HIST)

    run(go())
    assert ex.calls.count("place_order") == 2  # the second attempt hit the unique link id
    assert len(ex.orders) == 1 and ex.positions["BTCUSDT"].qty == pytest.approx(0.1)
    (o,) = PaperStore(reg).orders(d.id)
    assert o.status == "filled"


# ---------- exchange-side stops ----------


def test_exchange_stop_loss_is_attributed_to_the_strategy(env: dict[str, Any]) -> None:
    reg, ex = env["reg"], env["ex"]
    _v, d = paper_version(reg, hold=50)
    r = make_runner(env)

    async def go() -> None:
        await r.start()
        await feed(r, ex, N_HIST, 100.0)
        ex.set_price("BTCUSDT", 94.0)  # stop at 95 triggers on the exchange
        await r.sync_fills()

    run(go())
    slot = r.slots[d.id]
    assert slot.ledger.qty == 0
    (t,) = slot.trades
    assert t.exit_reason == "stop_loss" and t.exit_price == pytest.approx(95.0)


# ---------- reconciliation ----------


def test_mismatch_stops_strategy_then_kills(env: dict[str, Any]) -> None:
    reg, ex = env["reg"], env["ex"]
    _v, d = paper_version(reg, hold=50)
    r = make_runner(env)

    async def go() -> None:
        await r.start()
        await feed(r, ex, N_HIST)
        ex.positions["BTCUSDT"].qty += 0.5  # someone traded the symbol by hand
        await r.reconcile()
        assert r.slots[d.id].state.status == "stopped"
        assert killsw.kill_requested(reg) is None
        await r.reconcile()  # still wrong
        assert killsw.kill_requested(reg) is not None

    run(go())
    assert any("ledger mismatch" in a.message for a in reg.list_alerts())


def test_position_without_stop_gets_it_restored(env: dict[str, Any]) -> None:
    reg, ex = env["reg"], env["ex"]
    _v, d = paper_version(reg, hold=50)
    r = make_runner(env)

    async def go() -> None:
        await r.start()
        await feed(r, ex, N_HIST)
        ex.positions["BTCUSDT"].sl = None  # removed by hand on the exchange
        await r.reconcile()

    run(go())
    assert ex.positions["BTCUSDT"].sl == pytest.approx(95.0)
    assert r.slots[d.id].state.status == "running"


# ---------- kill switch ----------


def test_kill_flattens_everything(env: dict[str, Any]) -> None:
    reg, ex = env["reg"], env["ex"]
    _v1, d1 = paper_version(reg, "BTCUSDT", hold=50)
    _v2, d2 = paper_version(reg, "ETHUSDT", hold=51)
    assert d1.id != d2.id
    r = make_runner(env)

    async def go() -> dict[str, Any]:
        await r.start()
        await feed(r, ex, N_HIST, symbol="BTCUSDT")
        await feed(r, ex, N_HIST, symbol="ETHUSDT")
        from incubator.core.models import OrderIntent

        # a resting limit order too
        await r._place(
            r.slots[d1.id],
            OrderIntent(side="buy", qty=0.1, type="limit", price=90, stop_loss=80),
            f"i{d1.id}-x-0",
            100.0,
        )
        killsw.request_kill(reg, "test", "test")
        await r.check_control()
        return json.loads(reg.get_flag(killsw.KILL_DONE)[0])  # type: ignore[index]

    res = run(go())
    assert res["ok"] and res["seconds"] < 10
    assert ex.positions["BTCUSDT"].qty == 0 and ex.positions["ETHUSDT"].qty == 0
    assert not [o for o in ex.orders.values() if o.status == "open"]
    for did in (d1.id, d2.id):
        st = PaperStore(reg).load_strategy(did)
        assert st is not None and st.status == "stopped"
        assert Ledger.from_state(st.ledger).qty == 0
    assert killsw.kill_requested(reg) is None


def test_offline_kill(env: dict[str, Any]) -> None:
    reg, ex = env["reg"], env["ex"]
    paper_version(reg, hold=50)
    r = make_runner(env)

    async def go() -> None:
        await r.start()
        await feed(r, ex, N_HIST)

    run(go())  # the runner "crashes" with an open position
    res = run(offline_kill(reg, ex, "test"))
    assert res["ok"] and ex.positions["BTCUSDT"].qty == 0


# ---------- restart recovery ----------


def test_restart_mid_trade_leaves_no_orphans(env: dict[str, Any]) -> None:
    reg, ex = env["reg"], env["ex"]
    _v, d = paper_version(reg, hold=50)
    r1 = make_runner(env)

    async def first() -> None:
        await r1.start()
        await feed(r1, ex, N_HIST)  # long 0.1 with a stop at 95

    run(first())
    # the process dies; while it is down the stop triggers and an order is half-sent
    ex.set_price("BTCUSDT", 94.0, T0 + (N_HIST + 2) * H)
    from incubator.paper.store import PaperOrder

    PaperStore(reg).save_order(
        PaperOrder(
            link_id=f"i{d.id}-999-0",
            deployment_id=d.id,
            symbol="BTCUSDT",
            side="buy",
            type="market",
            qty=0.01,
            status="submitting",
        )
    )
    env["clock"].ms = T0 + (N_HIST + 2) * H + 2000
    r2 = make_runner(env)
    run(r2.start())
    slot = r2.slots[d.id]
    assert slot.ledger.qty == 0 == ex.positions["BTCUSDT"].qty
    assert [t.exit_reason for t in slot.trades] == ["stop_loss"]
    statuses = {o.link_id: o.status for o in PaperStore(reg).orders(d.id)}
    assert statuses[f"i{d.id}-999-0"] == "failed"
    assert not [o for o in ex.orders.values() if o.status == "open"]
    assert slot.state.status == "running"


def test_state_from_another_exchange_is_refused(env: dict[str, Any]) -> None:
    reg, ex = env["reg"], env["ex"]
    v, _d = paper_version(reg)
    run(make_runner(env).start())
    other = SimExchange(instruments=ex.instruments, candles=ex.candles, name="other")
    other.set_price("BTCUSDT", 100.0)
    r = make_runner(env, other)
    with pytest.raises(StartupError):
        run(r.start())
    assert any("paper reset" in a.message for a in reg.list_alerts() if a.version_id == v.id)


# ---------- limits ----------


def test_drawdown_limit_retires_the_strategy(env: dict[str, Any]) -> None:
    reg, ex = env["reg"], env["ex"]
    env["cfg"].risk.max_drawdown = 0.001  # 1 USDT on 1000
    env["cfg"].risk.account_max_drawdown = 0.5
    v, d = paper_version(reg, qty=1.0, stop_pct=0.4, hold=50)
    r = make_runner(env)

    async def go() -> None:
        await r.start()
        await feed(r, ex, N_HIST, 100.0)  # long 1 @ 100
        await feed(r, ex, N_HIST + 1, 98.0)  # -2 USDT

    run(go())
    assert reg.get_version(v.id).stage == "retired"  # type: ignore[union-attr]
    assert ex.positions["BTCUSDT"].qty == 0
    assert r.slots[d.id].state.status == "stopped"


def test_daily_loss_pauses_until_next_day() -> None:
    rm = RiskManager(RiskConfig(daily_loss_limit=0.05, max_drawdown=0.5))
    assert rm.check_limits(1000, 1000, 1000) is None
    b = rm.check_limits(940, 1000, 1000)
    assert b is not None and b.action == "pause"
    b = rm.check_limits(400, 1000, 1000)
    assert b is not None and b.action == "retire"


# ---------- the async main loop ----------


def test_run_loop_trades_on_streamed_bars_and_stops_on_kill(env: dict[str, Any]) -> None:
    reg, ex = env["reg"], env["ex"]
    env["cfg"].paper.control_poll_seconds = 0.05
    env["cfg"].paper.fill_poll_seconds = 0.1
    _v, d = paper_version(reg, hold=50)
    r = make_runner(env)

    async def go() -> str:
        task = asyncio.create_task(r.run())
        for _ in range(100):
            if r.slots and ex._on_bar:
                break
            await asyncio.sleep(0.02)
        env["clock"].ms = T0 + (N_HIST + 1) * H + 1000
        ex.emit_bar("BTCUSDT", Timeframe.H1, bar(N_HIST))  # as the WS thread would
        for _ in range(100):
            if r.slots[d.id].ledger.qty:
                break
            await asyncio.sleep(0.02)
        assert killsw.runner_alive(reg) is not None
        killsw.request_kill(reg, "test", "test")
        return await asyncio.wait_for(task, 10)

    reason = run(go())
    assert reason.startswith("kill switch")
    assert ex.positions["BTCUSDT"].qty == 0
    assert killsw.runner_alive(reg) is None


def test_ledger_entry_ts_survives_state_and_resets_on_flip() -> None:
    led = Ledger(symbol="BTCUSDT", capital=1000, qty_step=0.001, bar_ms=H)
    led.apply_fill("buy", 0.1, 100, 0.0, T0, "order")
    assert Ledger.from_state(led.to_state()).position.entry_ts == T0
    led.apply_fill("sell", 0.2, 101, 0.0, T0 + H, "order")  # flip
    assert led.position.entry_ts == T0 + H
    led.apply_fill("buy", 0.1, 100, 0.0, T0 + 2 * H, "order")
    assert led.position.entry_ts == 0


def test_offline_kill_closes_a_shared_symbol_under_its_active_deployment(
    env: dict[str, Any],
) -> None:
    """An undeployed deployment's old state on the same symbol must not own the close."""
    reg, ex = env["reg"], env["ex"]
    store = PaperStore(reg)
    _v1, d1 = paper_version(reg, "BTCUSDT", hold=50)
    r1 = make_runner(env)

    async def first() -> None:
        await r1.start()
        await feed(r1, ex, N_HIST)

    run(first())
    run(offline_kill(reg, ex, "flatten d1"))
    store.deactivate_deployment(d1.id, "undeployed")
    _v2, d2 = paper_version(reg, "BTCUSDT", qty=0.2, hold=50)
    r2 = make_runner(env)

    async def second() -> None:
        await r2.start()
        await feed(r2, ex, N_HIST + 1)

    run(second())
    assert ex.positions["BTCUSDT"].qty == pytest.approx(0.2)
    res = run(offline_kill(reg, ex, "test"))
    assert res["ok"] and ex.positions["BTCUSDT"].qty == 0
    closes = [o for o in store.orders() if o.tag == "kill switch" and o.created_ts]
    assert closes[0].deployment_id == d2.id and closes[0].link_id.startswith(f"k{d2.id}-")
    # the runner restarts with the close booked to d2's ledger: no mismatch
    env["clock"].ms += 2000
    r3 = make_runner(env)
    run(r3.start())
    assert r3.slots[d2.id].ledger.qty == 0
    assert not any("mismatch" in a.message for a in reg.list_alerts())
