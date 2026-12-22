"""Paper-trading routes: live status (REST and a WebSocket push) and the kill switch.

The dashboard never talks to the exchange and never reads API keys. The kill
button sets the kill flag in the registry; the running paper runner sees it
within `paper.control_poll_seconds`, flattens everything and reports back.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel

from incubator.core.config import AppConfig
from incubator.paper.ledger import Ledger
from incubator.paper.store import OPEN_STATUSES, PaperStore
from incubator.registry.repo import Registry
from incubator.risk import kill as killsw


class KillRequest(BaseModel):
    reason: str = "dashboard kill button"


def paper_status(registry: Registry) -> dict[str, Any]:
    store = PaperStore(registry)
    hb = killsw.runner_alive(registry)
    done = registry.get_flag(killsw.KILL_DONE)
    out: list[dict[str, Any]] = []
    for st in store.list_strategies():
        v = registry.get_version(st.version_id)
        led = Ledger.from_state(st.ledger)
        run = registry.get_run(st.run_id)
        ts, eq = registry.get_equity(st.run_id)
        out.append(
            {
                "deployment_id": st.deployment_id,
                "version_id": st.version_id,
                "strategy": v.strategy if v else "?",
                "version": v.version if v else "?",
                "stage": v.stage if v else "?",
                "params": v.params if v else {},
                "symbol": st.symbol,
                "timeframe": st.timeframe,
                "status": st.status,
                "status_reason": st.status_reason,
                "run_id": st.run_id,
                "capital": st.capital,
                "position": {
                    "qty": led.qty,
                    "entry_price": led.entry,
                    "stop_loss": led.stop_loss,
                    "take_profit": led.take_profit,
                },
                "wallet": led.wallet,
                "equity": eq[-1] if eq else led.wallet,
                "equity_ts": ts[-1] if ts else None,
                "realized": led.realized,
                "fees": led.fees,
                "funding": led.funding,
                "metrics": run.metrics if run else {},
                "n_trades": run.n_trades if run else 0,
                "last_bar_ts": st.last_bar_ts,
                "last_signals": st.last_signals,
                "open_orders": [
                    o.model_dump() for o in store.orders(st.deployment_id, statuses=OPEN_STATUSES)
                ],
                "recent_orders": [o.model_dump() for o in store.orders(st.deployment_id, limit=10)],
                "recent_fills": store.fills(st.deployment_id, limit=10),
            }
        )
    return {
        "runner": hb,
        "kill_pending": killsw.kill_requested(registry),
        "last_kill": json.loads(done[0]) if done else None,
        "strategies": out,
        "paper_stage": [v.model_dump() for v in registry.list_versions(stage="paper")],
        "deployments": [d.model_dump() for d in store.list_deployments()],
    }


def add_paper_routes(app: FastAPI, cfg: AppConfig, registry: Registry) -> None:
    @app.get("/api/paper/status")
    def status() -> dict[str, Any]:
        return paper_status(registry)

    @app.post("/api/kill")
    def kill(req: KillRequest) -> dict[str, Any]:
        if not killsw.runner_alive(registry):
            raise HTTPException(
                409,
                "the paper runner is not running, so nothing here can flatten the account; "
                "run `incubator kill` in a terminal (it uses the demo keys from .env)",
            )
        ts = killsw.request_kill(registry, req.reason, "dashboard")
        return {"requested": True, "ts": ts}

    @app.websocket("/api/paper/ws")
    async def ws(sock: WebSocket) -> None:
        await sock.accept()
        try:
            while True:
                data = await asyncio.to_thread(paper_status, registry)
                await sock.send_text(json.dumps(data, default=str))
                await asyncio.sleep(2)
        except (WebSocketDisconnect, RuntimeError):
            return
