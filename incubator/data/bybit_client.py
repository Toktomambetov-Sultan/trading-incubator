"""Read-only Bybit V5 public market-data client (pybit, no API keys).

This client is built without keys and exposes only public market endpoints, so
it cannot place orders or read account data. Historical candles are public and
identical on mainnet and demo, so the default host is api.bybit.com.

Behaviour, from pybit 5.18 source and the Bybit rate-limit docs:
- retCode 10006 ("Too many visits") is retried by pybit after the reset time.
- HTTP 403 means an IP ban of at least 10 minutes. We stop immediately and
  raise RateLimitBanError instead of retrying, which would extend the ban.
- Network errors are retried by pybit when force_retry=True.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from pybit.exceptions import FailedRequestError
from pybit.unified_trading import HTTP

log = logging.getLogger(__name__)


class RateLimitBanError(RuntimeError):
    pass


class BybitMarketClient:
    def __init__(
        self,
        *,
        request_interval: float = 0.1,
        timeout: float = 10,
        max_retries: int = 5,
        demo: bool = False,
    ) -> None:
        self._http = HTTP(
            demo=demo,
            timeout=int(timeout),
            max_retries=max(1, max_retries),
            retry_delay=2,
            force_retry=True,
            log_requests=False,
        )
        self._interval = request_interval
        self._last = 0.0

    def _call(self, method: str, **params: Any) -> dict[str, Any]:
        wait = self._last + self._interval - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        try:
            resp: dict[str, Any] = getattr(self._http, method)(**params)
        except FailedRequestError as e:
            if e.status_code == 403:
                raise RateLimitBanError(
                    "Bybit returned HTTP 403: the IP rate limit was breached (or the region is "
                    "blocked). Wait at least 10 minutes before retrying."
                ) from e
            raise
        finally:
            self._last = time.monotonic()
        result: dict[str, Any] = resp.get("result") or {}
        return result

    def get_kline(
        self, *, category: str, symbol: str, interval: str, start: int, end: int, limit: int
    ) -> list[list[str]]:
        r = self._call(
            "get_kline",
            category=category,
            symbol=symbol,
            interval=interval,
            start=start,
            end=end,
            limit=limit,
        )
        rows: list[list[str]] = r.get("list") or []
        return rows

    def get_funding_history(
        self, *, category: str, symbol: str, start_time: int, end_time: int, limit: int
    ) -> list[dict[str, Any]]:
        r = self._call(
            "get_funding_rate_history",
            category=category,
            symbol=symbol,
            startTime=start_time,
            endTime=end_time,
            limit=limit,
        )
        rows: list[dict[str, Any]] = r.get("list") or []
        return rows

    def get_instrument(self, *, category: str, symbol: str) -> dict[str, Any] | None:
        r = self._call("get_instruments_info", category=category, symbol=symbol)
        items: list[dict[str, Any]] = r.get("list") or []
        return next((i for i in items if i.get("symbol") == symbol), None)
