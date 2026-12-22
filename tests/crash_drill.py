"""Crash drill worker: runs a paper runner against an exchange kept in a file,
until the test kills the process (hard, like a power cut).

`FileExchange` loads the SimExchange from disk for every call and saves it
atomically afterwards, so, as with a real exchange, its state survives the
client process: an order either reached it or not, whatever the runner had
time to record.

Run: python -m tests.crash_drill <workdir> <seed>
"""

from __future__ import annotations

import asyncio
import os
import pickle
import random
import sys
import threading
from pathlib import Path
from typing import Any

from incubator.core.alerts import Alerter
from incubator.core.config import AlertsConfig, AppConfig, RegistryConfig, RiskConfig
from incubator.paper import runner as runner_mod
from incubator.paper.runner import PaperRunner
from incubator.paper.sim_exchange import SimExchange
from incubator.registry.repo import Registry
from tests.test_paper import T0, Clock, H, Probe, feed

SYMBOLS = ("BTCUSDT", "ETHUSDT")


class FileExchange:
    name = "sim"

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def load(self) -> SimExchange:
        ex: SimExchange = pickle.loads(self.path.read_bytes())
        return ex

    def save(self, ex: SimExchange) -> None:
        tmp = self.path.with_name(f"{self.path.name}.{threading.get_ident()}.tmp")
        tmp.write_bytes(pickle.dumps(ex))
        os.replace(tmp, self.path)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_") or not callable(getattr(SimExchange, name, None)):
            raise AttributeError(name)

        def call(*args: Any, **kwargs: Any) -> Any:
            with self._lock:
                ex = self.load()
                try:
                    return getattr(ex, name)(*args, **kwargs)
                finally:
                    self.save(ex)

        return call


def config(workdir: Path) -> AppConfig:
    cfg = AppConfig(registry=RegistryConfig(path=workdir / "reg.db"))
    cfg.paper.history_bars = 200
    cfg.risk = RiskConfig(max_position_pct=5.0, max_leverage=5.0)
    return cfg


def make_runner(workdir: Path, ex: FileExchange, reg: Registry) -> PaperRunner:
    runner_mod.get_strategy = lambda name: {"probe": Probe}[name]  # type: ignore[assignment]
    now = ex.load().now
    return PaperRunner(
        config(workdir), reg, ex, Alerter(reg, AlertsConfig()), clock=Clock(now + 1000)
    )


def next_bar(ex: FileExchange) -> int:
    return int((ex.load().now - T0) // H)


async def trade_forever(workdir: Path, seed: int) -> None:
    reg = Registry(config(workdir).registry.path)
    ex = FileExchange(workdir / "exchange.pkl")
    r = make_runner(workdir, ex, reg)
    await r.start()
    print("ready", flush=True)
    rnd = random.Random(seed)
    price = {s: ex.load().prices[s] for s in SYMBOLS}
    i = next_bar(ex)
    while True:
        for s in SYMBOLS:
            price[s] = round(price[s] * (1 + rnd.uniform(-0.04, 0.04)), 2)
            await feed(r, ex, i, close=price[s], symbol=s)  # type: ignore[arg-type]
        await r.sync_fills()
        if i % 4 == 0:
            await r.reconcile()
        i += 1


if __name__ == "__main__":
    asyncio.run(trade_forever(Path(sys.argv[1]), int(sys.argv[2])))
