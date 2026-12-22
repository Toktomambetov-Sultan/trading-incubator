"""CLI paper commands and the kill switch, against a SimExchange."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path
from typing import Any

import yaml
from typer.testing import CliRunner

from incubator import cli
from incubator.paper.ledger import Ledger
from incubator.paper.store import PaperStore
from incubator.risk import kill as killsw
from tests.test_paper import N_HIST, _discover_probe, env, feed, make_runner, paper_version, run

__all__ = ["_discover_probe", "env"]

cli_runner = CliRunner()


def _config(env: dict[str, Any], tmp_path: Path) -> Path:
    p = tmp_path / "cfg.yaml"
    p.write_text(
        yaml.safe_dump({"registry": {"path": str(env["cfg"].registry.path)}}), encoding="utf-8"
    )
    return p


def _open_trade(env: dict[str, Any]) -> tuple[int, int]:
    """A probe version deployed on BTCUSDT holding a long; returns (version, deployment)."""
    v, d = paper_version(env["reg"], "BTCUSDT", hold=50)
    r = make_runner(env)

    async def go() -> None:
        await r.start()
        await feed(r, env["ex"], N_HIST)
        await r.sync_fills()

    run(go())
    assert env["ex"].positions["BTCUSDT"].qty > 0
    return v.id, d.id


def test_status_reset_and_offline_kill(
    env: dict[str, Any], tmp_path: Path, monkeypatch: Any
) -> None:
    cfg = _config(env, tmp_path)
    monkeypatch.setattr(cli, "exchange_factory", lambda simulate: env["ex"])
    vid, did = _open_trade(env)

    out = cli_runner.invoke(cli.app, ["paper", "status", "--config", str(cfg)])
    assert out.exit_code == 0, out.output
    assert "not running" in out.output and f"#{did} probe v1 (#{vid}) BTCUSDT" in out.output

    out = cli_runner.invoke(cli.app, ["paper", "reset", str(did), "--config", str(cfg)])
    assert out.exit_code == 1 and "holds a position" in out.output

    out = cli_runner.invoke(cli.app, ["kill", "--config", str(cfg)])
    assert out.exit_code == 0, out.output
    assert "flattening directly" in out.output and "done" in out.output
    assert env["ex"].positions["BTCUSDT"].qty == 0
    # the ledger catches up from the kill execution when the runner next starts
    r = make_runner(env)
    run(r.start())
    st = PaperStore(env["reg"]).load_strategy(did)
    assert st is not None and Ledger.from_state(st.ledger).qty == 0
    # a kill is sticky: the strategy stays stopped (no mismatch) until `paper reset`
    assert st.status == "stopped" and st.status_reason.startswith("kill switch"), st
    assert not r.slots[did].active

    out = cli_runner.invoke(cli.app, ["paper", "reset", str(did), "--config", str(cfg)])
    assert out.exit_code == 0 and "reset" in out.output
    assert PaperStore(env["reg"]).load_strategy(did) is None


def test_start_carries_out_a_pending_kill(
    env: dict[str, Any], tmp_path: Path, monkeypatch: Any
) -> None:
    cfg = _config(env, tmp_path)
    monkeypatch.setattr(cli, "exchange_factory", lambda simulate: env["ex"])
    _open_trade(env)
    # pressed while no runner was alive (e.g. right after a crash)
    killsw.request_kill(env["reg"], "pressed during a crash", "dashboard")
    out = cli_runner.invoke(cli.app, ["paper", "start", "--config", str(cfg)])
    assert out.exit_code == 0, out.output
    assert "kill is pending" in out.output and "done" in out.output
    assert env["ex"].positions["BTCUSDT"].qty == 0
    assert killsw.kill_requested(env["reg"]) is None

    killsw.request_kill(env["reg"], "left over", "test")
    out = cli_runner.invoke(cli.app, ["paper", "reset-kill", "--config", str(cfg)])
    assert out.exit_code == 0 and killsw.kill_requested(env["reg"]) is None


def test_stale_heartbeat_from_a_crashed_runner_does_not_block_start(
    env: dict[str, Any],
) -> None:
    reg = env["reg"]
    paper_version(reg)
    r = make_runner(env)
    run(r.start())
    r.heartbeat()  # then the process "dies": nobody rewrites it
    waited: list[float] = []
    assert not killsw.runner_still_beating(reg, sleep=waited.append)
    assert waited == [5.0]

    def live(s: float) -> None:  # a live runner rewrites it meanwhile
        time.sleep(0.01)
        r.heartbeat()

    assert killsw.runner_still_beating(reg, sleep=live)
    reg.clear_flag(killsw.HEARTBEAT)
    assert not killsw.runner_still_beating(reg, sleep=waited.append)
    assert waited == [5.0]  # no heartbeat at all: no wait


def test_kill_command_stops_a_running_runner(
    env: dict[str, Any], tmp_path: Path, monkeypatch: Any
) -> None:
    cfg = _config(env, tmp_path)
    _open_trade(env)
    env["cfg"].paper.control_poll_seconds = 0.05
    r = make_runner(env)
    result: dict[str, Any] = {}
    t = threading.Thread(target=lambda: result.setdefault("reason", asyncio.run(r.run())))
    t.start()
    try:
        deadline = time.time() + 10
        while not killsw.runner_alive(env["reg"]) and time.time() < deadline:
            time.sleep(0.05)
        assert killsw.runner_alive(env["reg"])
        out = cli_runner.invoke(cli.app, ["kill", "--reason", "test", "--config", str(cfg)])
        assert out.exit_code == 0, out.output
        assert "kill requested" in out.output and "done" in out.output
    finally:
        t.join(15)
    assert not t.is_alive()
    assert "kill" in result["reason"]
    assert env["ex"].positions["BTCUSDT"].qty == 0
    assert not [o for o in env["ex"].orders.values() if o.status == "open"]


def test_deploy_undeploy_cli(env: dict[str, Any], tmp_path: Path, monkeypatch: Any) -> None:
    cfg = _config(env, tmp_path)
    vid, did = _open_trade(env)
    store = PaperStore(env["reg"])

    def paper(*args: str) -> Any:
        return cli_runner.invoke(cli.app, ["paper", *args, "--config", str(cfg)])

    out = paper("deploy", str(vid), "--symbol", "BTCUSDT")
    assert out.exit_code == 1 and "already traded" in out.output
    out = paper("deploy", str(vid), "--symbol", "ETHUSDT")
    assert out.exit_code == 0, out.output
    eth = [d for d in store.list_deployments() if d.symbol == "ETHUSDT"]
    assert len(eth) == 1 and eth[0].version_id == vid and f"#{eth[0].id}" in out.output

    out = paper("undeploy", str(did))
    assert out.exit_code == 1 and "holds a position" in out.output
    out = paper("undeploy", str(eth[0].id))
    assert out.exit_code == 0, out.output
    assert not store.get_deployment(eth[0].id).active  # type: ignore[union-attr]
    out = paper("undeploy", str(did), "--force")
    assert out.exit_code == 0, out.output
    assert store.list_deployments() == []

    # a version that is not in stage paper cannot be deployed
    env["reg"].set_stage(vid, "retired", "test")
    out = paper("deploy", str(vid), "--symbol", "ETHUSDT")
    assert out.exit_code == 1 and "stage paper" in out.output

    # refused while the runner runs
    env["reg"].set_flag(killsw.HEARTBEAT, json.dumps({"exchange": "sim"}))
    out = paper("deploy", str(vid), "--symbol", "ETHUSDT")
    assert out.exit_code == 1 and "stop the paper runner" in out.output
    out = paper("undeploy", str(did))
    assert out.exit_code == 1 and "stop the paper runner" in out.output


def test_undeploy_refuses_open_orders(env: dict[str, Any], tmp_path: Path) -> None:
    from incubator.paper.store import PaperOrder

    cfg = _config(env, tmp_path)
    _v, d = paper_version(env["reg"], "BTCUSDT", hold=50)
    store = PaperStore(env["reg"])
    store.save_order(
        PaperOrder(
            link_id=f"i{d.id}-1-0",
            deployment_id=d.id,
            symbol="BTCUSDT",
            side="buy",
            type="limit",
            qty=0.1,
            price=90,
            status="open",
        )
    )
    out = cli_runner.invoke(cli.app, ["paper", "undeploy", str(d.id), "--config", str(cfg)])
    assert out.exit_code == 1 and "open order" in out.output
    assert store.get_deployment(d.id).active  # type: ignore[union-attr]
    out = cli_runner.invoke(
        cli.app, ["paper", "undeploy", str(d.id), "--force", "--config", str(cfg)]
    )
    assert out.exit_code == 1 and "open order" in out.output  # --force covers positions only
