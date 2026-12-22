"""Paper deployments: one strategy version may trade several symbols."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from incubator.paper.store import PaperStore
from incubator.registry.repo import Registry, RegistrySchemaError
from tests.test_paper import paper_version

OLD_LAYOUT = """
DROP TABLE paper_strategies; DROP TABLE paper_orders; DROP TABLE paper_fills;
DROP TABLE IF EXISTS paper_deployments;
CREATE TABLE paper_strategies (version_id INTEGER PRIMARY KEY, run_id VARCHAR(40),
  symbol VARCHAR(30), timeframe VARCHAR(10), status VARCHAR(20), status_reason TEXT,
  capital FLOAT, ledger JSON, last_bar_ts INTEGER, last_signals JSON, fill_cursor_ts INTEGER,
  day VARCHAR(10), day_start_equity FLOAT, peak_equity FLOAT, updated_ts INTEGER);
CREATE TABLE paper_orders (link_id VARCHAR(40) PRIMARY KEY, version_id INTEGER,
  exchange_id VARCHAR(64), symbol VARCHAR(30), side VARCHAR(5), type VARCHAR(10), qty FLOAT,
  price FLOAT, stop_loss FLOAT, take_profit FLOAT, reduce_only BOOLEAN, tag VARCHAR(50),
  status VARCHAR(20), filled_qty FLOAT, avg_price FLOAT, reason TEXT, created_ts INTEGER,
  updated_ts INTEGER);
CREATE TABLE paper_fills (exec_id VARCHAR(64) PRIMARY KEY, version_id INTEGER,
  link_id VARCHAR(40), symbol VARCHAR(30), side VARCHAR(5), qty FLOAT, price FLOAT, fee FLOAT,
  exec_type VARCHAR(20), reason VARCHAR(20), ts INTEGER);
"""


def _old_db(tmp_path: Path, rows: bool) -> tuple[Path, int]:
    path = tmp_path / "registry.db"
    reg = Registry(path)
    v, _ = paper_version(reg, "ETHUSDT")
    reg.close()
    con = sqlite3.connect(path)
    con.executescript(OLD_LAYOUT)
    if rows:
        con.execute(
            "INSERT INTO paper_fills VALUES ('e1', 1, 'i1-1', 'ETHUSDT', 'buy', 1, 1, 0, "
            "'Trade', 'order', 1)"
        )
    con.commit()
    con.close()
    return path, v.id


def _columns(path: Path, table: str) -> set[str]:
    con = sqlite3.connect(path)
    try:
        return {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
    finally:
        con.close()


def test_old_layout_empty_is_migrated_and_paper_versions_get_deployments(tmp_path: Path) -> None:
    path, vid = _old_db(tmp_path, rows=False)
    reg = Registry(path)
    try:
        deps = PaperStore(reg).list_deployments()
        assert [(d.version_id, d.symbol, d.active) for d in deps] == [(vid, "ETHUSDT", True)]
    finally:
        reg.close()
    assert "deployment_id" in _columns(path, "paper_strategies")
    assert "deployment_id" in _columns(path, "paper_orders")
    assert "deployment_id" in _columns(path, "paper_fills")
    assert "version_id" not in _columns(path, "paper_fills")
    # opening again changes nothing
    reg = Registry(path)
    try:
        assert len(PaperStore(reg).list_deployments(active_only=False)) == 1
    finally:
        reg.close()


def test_old_layout_with_rows_is_refused(tmp_path: Path) -> None:
    path, _ = _old_db(tmp_path, rows=True)
    with pytest.raises(RegistrySchemaError, match="old one-row-per-version") as e:
        Registry(path)
    assert str(path) in str(e.value)


def test_one_active_deployment_per_symbol(tmp_path: Path) -> None:
    reg = Registry(tmp_path / "r.db")
    try:
        store = PaperStore(reg)
        v1, d1 = paper_version(reg, "BTCUSDT", qty=0.1)
        v2 = reg.set_stage(
            reg.get_or_create_version(
                strategy="probe",
                version="1",
                source_hash=v1.source_hash,
                params={**v1.params, "qty": 0.2},
                symbol="BTCUSDT",
                timeframe="1h",
            ).id,
            "paper",
            "test",
        )
        with pytest.raises(ValueError, match="BTCUSDT"):
            store.create_deployment(v2.id, "BTCUSDT")
        store.deactivate_deployment(d1.id, "moved")
        got = store.get_deployment(d1.id)
        assert got is not None and not got.active and got.reason == "moved"
        d2 = store.create_deployment(v2.id, "BTCUSDT")
        assert [d.id for d in store.list_deployments()] == [d2.id]
        assert {d.id for d in store.list_deployments(active_only=False)} == {d1.id, d2.id}
    finally:
        reg.close()


def test_same_version_two_symbols_two_deployments(tmp_path: Path) -> None:
    reg = Registry(tmp_path / "r.db")
    try:
        store = PaperStore(reg)
        v, d1 = paper_version(reg, "BTCUSDT")
        d2 = store.create_deployment(v.id, "ETHUSDT")
        assert d1.id != d2.id
        assert {(d.version_id, d.symbol) for d in store.list_deployments()} == {
            (v.id, "BTCUSDT"),
            (v.id, "ETHUSDT"),
        }
        assert store.get_deployment(999) is None
    finally:
        reg.close()
