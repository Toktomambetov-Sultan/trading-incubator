"""Alerts: stored in the registry (dashboard "Alerts" page) and, optionally,
sent to Telegram when TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are set.

Telegram is called with the standard library in a background thread, so a
slow or failing network never blocks trading. The bot token is never logged.
"""

from __future__ import annotations

import json
import logging
import threading
import urllib.request

from incubator.core.config import AlertsConfig, Secrets
from incubator.registry.repo import Registry

log = logging.getLogger(__name__)

ICON = {
    "info": "\u2139\ufe0f",
    "warning": "\u26a0\ufe0f",
    "error": "\u274c",
    "critical": "\U0001f6d1",
}


class Alerter:
    def __init__(
        self, registry: Registry, cfg: AlertsConfig, secrets: Secrets | None = None
    ) -> None:
        self.registry = registry
        self.cfg = cfg
        token = secrets.telegram_bot_token if secrets else None
        chat = secrets.telegram_chat_id if secrets else None
        self._token = token.get_secret_value() if (token and cfg.telegram) else None
        self._chat = chat if self._token else None
        self.sent: list[str] = []  # messages handed to Telegram (for tests)

    @property
    def telegram_enabled(self) -> bool:
        return bool(self._token and self._chat)

    def send(self, level: str, source: str, message: str, version_id: int | None = None) -> None:
        self.registry.add_alert(level, source, message, version_id)
        log_fn = log.warning if level in ("warning", "error", "critical") else log.info
        log_fn("alert", extra={"level": level, "source": source, "alert": message})
        if self.telegram_enabled:
            text = f"{ICON.get(level, '')} {source}: {message}"
            self.sent.append(text)
            threading.Thread(target=self._post, args=(text,), daemon=True).start()

    def _post(self, text: str) -> None:
        url = f"https://api.telegram.org/bot{self._token}/sendMessage"
        body = json.dumps({"chat_id": self._chat, "text": text}).encode()
        req = urllib.request.Request(url, body, {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                r.read()
        except Exception as e:  # never include the URL: it contains the token
            log.warning("telegram send failed", extra={"error": type(e).__name__})
