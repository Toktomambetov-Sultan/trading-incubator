"""Risk manager rules and the alerter, in isolation."""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Any

import pytest

from incubator.core.alerts import Alerter
from incubator.core.config import AlertsConfig, RiskConfig, Secrets
from incubator.core.models import OrderIntent, StopsIntent
from incubator.paper.ledger import Ledger
from incubator.registry.repo import Registry
from incubator.risk.manager import RiskManager


def ledger(qty: float = 0.0, sl: float | None = None) -> Ledger:
    led = Ledger(symbol="BTCUSDT", capital=1000.0, qty_step=0.001, bar_ms=3_600_000)
    led.qty, led.entry, led.stop_loss = qty, (100.0 if qty else 0.0), sl
    return led


def buy(qty: float = 1.0, **kw: Any) -> OrderIntent:
    return OrderIntent(side="buy", qty=qty, **kw)


class Clock:
    t = 1000.0

    def __call__(self) -> float:
        return self.t


def test_stop_loss_is_required_and_on_the_right_side() -> None:
    rm = RiskManager(RiskConfig())
    assert rm.check_order(buy(), ledger(), 100) == "order leaves a position without a stop-loss"
    assert "wrong side" in (rm.check_order(buy(stop_loss=101), ledger(), 100) or "")
    sell = OrderIntent(side="sell", qty=1, stop_loss=99)
    assert "wrong side" in (rm.check_order(sell, ledger(), 100) or "")
    assert rm.check_order(buy(stop_loss=90), ledger(), 100) is None
    # adding to a position keeps its stop; reversing needs a new one
    assert rm.check_order(buy(qty=1), ledger(qty=1, sl=90), 100) is None
    reverse = OrderIntent(side="sell", qty=2)
    assert rm.check_order(reverse, ledger(qty=1, sl=90), 100) is not None
    # closing exactly needs no stop
    assert rm.check_order(OrderIntent(side="sell", qty=1), ledger(qty=1, sl=90), 100) is None
    # unless the config allows it
    relaxed = RiskManager(RiskConfig(require_stop_loss=False))
    assert relaxed.check_order(buy(), ledger(), 100) is None


def test_size_and_leverage_limits() -> None:
    rm = RiskManager(RiskConfig(max_position_pct=1.0, max_leverage=1.0))
    assert "exceeds 100%" in (rm.check_order(buy(qty=11, stop_loss=90), ledger(), 100) or "")
    rm = RiskManager(RiskConfig(max_position_pct=5.0, max_leverage=2.0))
    assert "2x equity" in (rm.check_order(buy(qty=21, stop_loss=90), ledger(), 100) or "")
    assert rm.check_order(buy(qty=19, stop_loss=90), ledger(), 100) is None


def test_reduce_only_must_reduce() -> None:
    rm = RiskManager(RiskConfig())
    ro = OrderIntent(side="sell", qty=1, reduce_only=True)
    assert "does not reduce" in (rm.check_order(ro, ledger(), 100) or "")
    assert "does not reduce" in (rm.check_order(buy(reduce_only=True), ledger(1, 90), 100) or "")
    assert rm.check_order(ro, ledger(qty=1, sl=90), 100) is None


def test_order_rate_limit_window() -> None:
    clock = Clock()
    rm = RiskManager(RiskConfig(max_orders_per_minute=2), clock)
    it = buy(stop_loss=90)
    for _ in range(2):
        assert rm.check_order(it, ledger(), 100) is None
        rm.record_order()
    assert "orders in a minute" in (rm.check_order(it, ledger(), 100) or "")
    clock.t += 61
    assert rm.check_order(it, ledger(), 100) is None


def test_stops_changes() -> None:
    rm = RiskManager(RiskConfig())
    assert rm.check_stops(StopsIntent(stop_loss=90), ledger(), 100) == "no open position"
    assert "not allowed" in (rm.check_stops(StopsIntent(), ledger(1, 90), 100) or "")
    assert "wrong side" in (rm.check_stops(StopsIntent(stop_loss=101), ledger(1, 90), 100) or "")
    assert "wrong side" in (rm.check_stops(StopsIntent(stop_loss=99), ledger(-1, 110), 100) or "")
    assert rm.check_stops(StopsIntent(stop_loss=95), ledger(1, 90), 100) is None


def test_daily_loss_and_drawdown_limits() -> None:
    rm = RiskManager(RiskConfig(daily_loss_limit=0.05, max_drawdown=0.20))
    assert rm.check_limits(equity=990, day_start=1000, peak=1000) is None
    pause = rm.check_limits(equity=950, day_start=1000, peak=1000)
    assert pause is not None and pause.action == "pause"
    retire = rm.check_limits(equity=800, day_start=820, peak=1000)
    assert retire is not None and retire.action == "retire"


# ---------- alerts ----------


def secrets(**kw: Any) -> Secrets:
    return Secrets(_env_file=None, **kw)  # type: ignore[call-arg]


def test_alert_is_stored_without_telegram(tmp_path: Path) -> None:
    reg = Registry(tmp_path / "r.db")
    a = Alerter(reg, AlertsConfig(), secrets())
    a.send("warning", "runner", "hello", version_id=None)
    assert not a.telegram_enabled and a.sent == []
    assert [x.message for x in reg.list_alerts()] == ["hello"]


def test_telegram_send_and_failure_never_logs_the_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    reg = Registry(tmp_path / "r.db")
    token = "123456:SECRET-token-value"
    posted: list[dict[str, Any]] = []
    done = threading.Event()

    class Resp:
        def __enter__(self) -> Resp:
            return self

        def __exit__(self, *a: object) -> None:
            pass

        def read(self) -> bytes:
            return b"{}"

    def ok(req: Any, timeout: float) -> Resp:
        posted.append({"url": req.full_url, "body": json.loads(req.data)})
        done.set()
        return Resp()

    monkeypatch.setattr("urllib.request.urlopen", ok)
    a = Alerter(reg, AlertsConfig(), secrets(telegram_bot_token=token, telegram_chat_id="42"))
    a.send("critical", "runner", "kill switch")
    assert done.wait(5)
    assert posted[0]["body"]["chat_id"] == "42" and "kill switch" in posted[0]["body"]["text"]

    failed = threading.Event()

    def boom(req: Any, timeout: float) -> Resp:
        failed.set()
        raise OSError(f"cannot reach {req.full_url}")

    monkeypatch.setattr("urllib.request.urlopen", boom)
    with caplog.at_level(logging.DEBUG):
        a.send("info", "runner", "again")
        assert failed.wait(5)
        for t in threading.enumerate():
            if t is not threading.current_thread() and t.daemon:
                t.join(2)
    assert any("telegram send failed" in r.getMessage() for r in caplog.records)
    assert all(token not in (r.getMessage() + str(r.__dict__)) for r in caplog.records)

    off = Alerter(reg, AlertsConfig(telegram=False), secrets(telegram_bot_token=token))
    assert not off.telegram_enabled
