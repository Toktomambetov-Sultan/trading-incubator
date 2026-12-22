"""In-memory fake of the Bybit public market API, matching its documented
behaviour: klines newest-first, at most `limit` rows, inclusive start/end, and a
still-forming candle at the end of the series."""

from __future__ import annotations

from typing import Any

from incubator.core.timeframes import Timeframe


def synthetic_candles(
    start: int, count: int, tf: Timeframe, price: float = 100.0
) -> list[list[str]]:
    """Oldest-first raw rows in Bybit's string format."""
    rows = []
    for i in range(count):
        o = price + i * 0.5
        c = o + (0.25 if i % 2 else -0.25)
        rows.append(
            [
                str(start + i * tf.ms),
                f"{o}",
                f"{max(o, c) + 1}",
                f"{min(o, c) - 1}",
                f"{c}",
                "10",
                f"{10 * c}",
            ]
        )
    return rows


class FakeMarket:
    def __init__(self) -> None:
        self.klines: dict[tuple[str, str], list[list[str]]] = {}
        self.funding: dict[str, list[dict[str, Any]]] = {}
        self.instruments: dict[str, dict[str, Any]] = {}
        self.kline_calls: list[dict[str, Any]] = []
        self.funding_calls: list[dict[str, Any]] = []

    def add_klines(self, symbol: str, tf: Timeframe, rows: list[list[str]]) -> None:
        cur = {int(r[0]): r for r in self.klines.get((symbol, tf.bybit_interval), [])}
        cur.update({int(r[0]): r for r in rows})
        self.klines[(symbol, tf.bybit_interval)] = [cur[k] for k in sorted(cur)]

    def get_kline(
        self, *, category: str, symbol: str, interval: str, start: int, end: int, limit: int
    ) -> list[list[str]]:
        self.kline_calls.append({"start": start, "end": end, "limit": limit})
        rows = [r for r in self.klines.get((symbol, interval), []) if start <= int(r[0]) <= end]
        return list(reversed(rows[-limit:]))  # newest first, the newest `limit` rows

    def get_funding_history(
        self, *, category: str, symbol: str, start_time: int, end_time: int, limit: int
    ) -> list[dict[str, Any]]:
        self.funding_calls.append({"start": start_time, "end": end_time})
        rows = [
            r
            for r in self.funding.get(symbol, [])
            if start_time <= int(r["fundingRateTimestamp"]) <= end_time
        ]
        rows.sort(key=lambda r: int(r["fundingRateTimestamp"]))
        return list(reversed(rows[-limit:]))

    def get_instrument(self, *, category: str, symbol: str) -> dict[str, Any] | None:
        return self.instruments.get(symbol)
