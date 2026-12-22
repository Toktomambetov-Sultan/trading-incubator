import json
import logging
from pathlib import Path

import pytest
from pydantic import ValidationError

from incubator.core.config import AppConfig, Secrets, load_config
from incubator.core.logging import setup_logging
from incubator.core.timeframes import Timeframe

ROOT = Path(__file__).resolve().parents[1]


def test_default_yaml_loads() -> None:
    cfg = load_config(ROOT / "config" / "default.yaml")
    assert cfg.allow_live is False
    assert cfg.data.symbols == ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
    assert cfg.data.timeframes == [Timeframe.H1, Timeframe.M15]


def test_yaml_is_flexible(tmp_path: Path) -> None:
    p = tmp_path / "c.yaml"
    p.write_text("data:\n  symbols: [solusdt]\n  timeframes: [4h, 1D]\n  since: '2023-06-01'\n")
    cfg = load_config(p)
    assert cfg.data.symbols == ["SOLUSDT"]
    assert cfg.data.timeframes == [Timeframe.H4, Timeframe.D1]


def test_unknown_keys_and_live_rejected(tmp_path: Path) -> None:
    p = tmp_path / "c.yaml"
    p.write_text("data:\n  symbolz: [X]\n")
    with pytest.raises(ValidationError):
        load_config(p)
    p.write_text("allow_live: true\n")
    with pytest.raises(ValueError, match="allow_live"):
        load_config(p)
    with pytest.raises(ValidationError, match="unknown timeframe"):
        AppConfig.model_validate({"data": {"timeframes": ["1w"]}})


def test_secrets_demo_only(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)  # no .env here
    monkeypatch.setenv("INCUBATOR_ENV", "live")
    with pytest.raises(ValidationError, match="not supported in v1"):
        Secrets()
    monkeypatch.setenv("INCUBATOR_ENV", "demo")
    monkeypatch.setenv("BYBIT_LIVE_KEY", "must-not-be-read")
    s = Secrets()
    assert not any("live" in name for name in type(s).model_fields)


def test_secrets_never_printed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BYBIT_DEMO_KEY", "abc123secret")
    s = Secrets()
    assert "abc123secret" not in repr(s) and "abc123secret" not in str(s.model_dump())


def test_json_logs_redact(tmp_path: Path) -> None:
    path = setup_logging("test", tmp_path)
    logging.getLogger("x").info("hello", extra={"api_key": "abc", "rows": 3})
    for h in logging.getLogger().handlers:
        h.flush()
    line = json.loads(path.read_text(encoding="utf-8").strip().splitlines()[-1])
    assert line["msg"] == "hello" and line["rows"] == 3 and line["api_key"] == "***"
    for h in list(logging.getLogger().handlers):
        logging.getLogger().removeHandler(h)
        h.close()
