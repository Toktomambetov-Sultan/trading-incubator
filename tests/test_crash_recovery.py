"""Milestone 6 acceptance: kill the runner *process* mid-trade, restart it, and
nothing is orphaned (orders, positions, fills) and nothing is placed twice."""

from __future__ import annotations

import asyncio
import pickle
import random
import subprocess
import sys
import time
from pathlib import Path

from incubator.core.timeframes import Timeframe
from incubator.paper.sim_exchange import SimExchange
from incubator.paper.store import OPEN_STATUSES, PaperStore
from incubator.registry.repo import Registry
from incubator.risk import kill as killsw
from tests.crash_drill import SYMBOLS, FileExchange, make_runner
from tests.helpers import instrument
from tests.test_paper import N_HIST, T0, H, candles, paper_version

ROOT = Path(__file__).resolve().parents[1]


def _setup(workdir: Path) -> dict[str, int]:
    reg = Registry(workdir / "reg.db")
    # different params, so two distinct versions (a version's identity has no symbol)
    vids = {s: paper_version(reg, s, hold=2 + n).id for n, s in enumerate(SYMBOLS)}
    assert len(set(vids.values())) == len(SYMBOLS)
    reg.close()
    ex = SimExchange(
        instruments={s: instrument().model_copy(update={"symbol": s}) for s in SYMBOLS}
    )
    now = T0 + N_HIST * H + 5_000
    for s in SYMBOLS:
        ex.candles[(s, Timeframe.H1)] = candles(N_HIST, T0)
        ex.set_price(s, 100.0, now)
    (workdir / "exchange.pkl").write_bytes(pickle.dumps(ex))
    return vids


def _crash_worker(workdir: Path, seed: int, run_for: float) -> None:
    proc = subprocess.Popen(
        [sys.executable, "-m", "tests.crash_drill", str(workdir), str(seed)],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None
        line = proc.stdout.readline()
        assert line.strip() == "ready", (line, proc.stderr.read() if proc.stderr else "")
        time.sleep(run_for)
        assert proc.poll() is None, proc.stderr.read() if proc.stderr else ""
    finally:
        proc.kill()  # TerminateProcess / SIGKILL: no cleanup runs
        proc.wait(10)


def _check_recovered(workdir: Path, vids: dict[str, int]) -> int:
    """Restart in this process and check every invariant. Returns fills so far."""
    reg = Registry(workdir / "reg.db")
    fex = FileExchange(workdir / "exchange.pkl")
    r = make_runner(workdir, fex, reg)
    asyncio.run(r.start())
    ex = fex.load()
    store = PaperStore(reg)
    for s, vid in vids.items():
        slot = r.slots[vid]
        assert slot.state.status == "running", slot.state.status_reason
        # ledger == exchange, and an open position always has its stop-loss
        pos = ex.positions.get(s)
        qty = pos.qty if pos else 0.0
        assert abs(slot.ledger.qty - qty) < 1e-9, (s, slot.ledger.qty, qty)
        if qty:
            assert pos is not None and pos.sl is not None, f"{s} position without stop-loss"
        # every order is settled: nothing stuck "submitting", open here == open there
        mine = store.orders(vid, statuses=OPEN_STATUSES)
        assert not [o for o in mine if o.status == "submitting"]
        open_there = {k for k, o in ex.orders.items() if o.status == "open" and o.symbol == s}
        assert {o.link_id for o in mine} == open_there
    # every exchange execution is booked exactly once
    booked = sum(len(store.fills(vid, limit=100_000)) for vid in vids.values())
    assert booked == len(ex.fills)
    reg.close()
    return booked


def test_killing_the_runner_process_mid_trade_leaves_no_orphans(tmp_path: Path) -> None:
    vids = _setup(tmp_path)
    rnd = random.Random(7)
    fills = 0
    for round_ in range(6):
        _crash_worker(tmp_path, seed=round_, run_for=rnd.uniform(0.3, 2.0))
        fills = _check_recovered(tmp_path, vids)
    assert fills > 4, "the drill should have traded"

    # and the kill switch still flattens everything after all that
    reg = Registry(tmp_path / "reg.db")
    fex = FileExchange(tmp_path / "exchange.pkl")
    r = make_runner(tmp_path, fex, reg)

    async def kill() -> None:
        await r.start()
        killsw.request_kill(reg, "end of drill", "test")
        await r.check_control()

    asyncio.run(kill())
    ex = fex.load()
    assert all(p.qty == 0 for p in ex.positions.values())
    assert not [o for o in ex.orders.values() if o.status == "open"]
    reg.close()
