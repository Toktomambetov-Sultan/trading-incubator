"""Dashboard paper routes: status, kill button and WebSocket push."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from incubator.dashboard.api import create_app
from incubator.risk import kill as killsw
from tests.test_paper import N_HIST, _discover_probe, env, feed, make_runner, paper_version, run

__all__ = ["_discover_probe", "env"]


def _client(env: dict[str, Any]) -> TestClient:
    return TestClient(create_app(env["cfg"], serve_web=False))


def test_status_shows_runner_strategies_and_orders(env: dict[str, Any]) -> None:
    reg, ex = env["reg"], env["ex"]
    v, d = paper_version(reg, "BTCUSDT", hold=50)
    r = make_runner(env)

    async def go() -> None:
        await r.start()
        await feed(r, ex, N_HIST)
        await r.sync_fills()
        r.heartbeat()

    run(go())
    c = _client(env)
    s = c.get("/api/paper/status").json()
    assert s["runner"] is not None and s["kill_pending"] is None
    (st,) = s["strategies"]
    assert st["deployment_id"] == d.id and st["version_id"] == v.id
    assert st["strategy"] == "probe" and st["symbol"] == "BTCUSDT"
    assert st["position"]["qty"] > 0 and st["position"]["stop_loss"]
    assert st["recent_orders"] and st["recent_fills"]
    assert [p["id"] for p in s["paper_stage"]] == [v.id]


def test_kill_button_needs_a_running_runner(env: dict[str, Any]) -> None:
    reg = env["reg"]
    c = _client(env)
    res = c.post("/api/kill", json={})
    assert res.status_code == 409 and "incubator kill" in res.json()["detail"]
    assert killsw.kill_requested(reg) is None

    paper_version(reg, "BTCUSDT")
    r = make_runner(env)
    run(r.start())
    r.heartbeat()
    res = c.post("/api/kill", json={"reason": "panic"})
    assert res.status_code == 200
    pending = killsw.kill_requested(reg)
    assert pending is not None and pending["reason"] == "panic"
    assert c.get("/api/paper/status").json()["kill_pending"]["reason"] == "panic"


def test_websocket_pushes_status(env: dict[str, Any]) -> None:
    paper_version(env["reg"], "BTCUSDT")
    c = _client(env)
    with c.websocket_connect("/api/paper/ws") as ws:
        msg = ws.receive_json()
    assert msg["runner"] is None and msg["strategies"] == []
    assert len(msg["paper_stage"]) == 1
