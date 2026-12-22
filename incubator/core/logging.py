"""Structured JSON logging: one file per process, rotated daily at UTC midnight."""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
import sys
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
from typing import Any

_STD_ATTRS = set(vars(logging.LogRecord("", 0, "", 0, "", (), None))) | {"message", "asctime"}

# Defence in depth: anything that looks like a credential is masked before writing.
_SECRET_KEYS = re.compile(r"(key|secret|token|password|signature)", re.IGNORECASE)


def _redact(value: Any, key: str = "") -> Any:
    if key and _SECRET_KEYS.search(key):
        return "***"
    if isinstance(value, dict):
        return {k: _redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact(v) for v in value]
    return value


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": dt.datetime.fromtimestamp(record.created, tz=dt.UTC).isoformat(
                timespec="milliseconds"
            ),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for k, v in vars(record).items():
            if k not in _STD_ATTRS and not k.startswith("_"):
                payload[k] = _redact(v, k)
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str, ensure_ascii=False)


def setup_logging(process: str, log_dir: Path, level: str = "INFO", console: bool = False) -> Path:
    """Configure the root logger to write JSON lines to <log_dir>/<process>.log."""
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / f"{process}.log"
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
        h.close()
    fh = TimedRotatingFileHandler(path, when="midnight", utc=True, backupCount=30, encoding="utf-8")
    fh.setFormatter(JsonFormatter())
    root.addHandler(fh)
    if console:
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(JsonFormatter())
        root.addHandler(sh)
    root.setLevel(level)
    # pybit logs request details at DEBUG; keep third-party noise down.
    logging.getLogger("pybit").setLevel(logging.WARNING)
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    return path
