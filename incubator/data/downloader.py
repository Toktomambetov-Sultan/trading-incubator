"""Download candles, funding rates and instrument rules into the MarketStore.

Bybit returns klines newest-first in pages of at most 1000, so we page
backwards from `end` until we reach `since`. The newest row may be a candle
that is still forming; it is dropped so only closed candles are stored.
"""

from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Protocol

from incubator.core.models import Candle, DatasetKey, FundingRate, Instrument
from incubator.core.timeframes import Timeframe, floor_to_tf
from incubator.data.gaps import Gap
from incubator.data.store import DatasetInfo, MarketStore, candles_to_frame

log = logging.getLogger(__name__)

KLINE_PAGE = 1000  # Bybit maximum for /v5/market/kline
FUNDING_PAGE = 200  # Bybit maximum for /v5/market/funding/history


class MarketDataClient(Protocol):
    """Public market-data calls the downloader needs. BybitMarketClient implements
    it; tests use an in-memory fake."""

    def get_kline(
        self, *, category: str, symbol: str, interval: str, start: int, end: int, limit: int
    ) -> list[list[str]]: ...

    def get_funding_history(
        self, *, category: str, symbol: str, start_time: int, end_time: int, limit: int
    ) -> list[dict[str, Any]]: ...

    def get_instrument(self, *, category: str, symbol: str) -> dict[str, Any] | None: ...


def now_ms() -> int:
    return int(dt.datetime.now(dt.UTC).timestamp() * 1000)


def date_to_ms(d: dt.date) -> int:
    return int(dt.datetime(d.year, d.month, d.day, tzinfo=dt.UTC).timestamp() * 1000)


def parse_kline_row(row: list[str]) -> Candle:
    ts, o, h, low, c, v, t = row[:7]
    return Candle(
        ts=int(ts),
        open=float(o),
        high=float(h),
        low=float(low),
        close=float(c),
        volume=float(v),
        turnover=float(t),
    )


def fetch_candles(
    client: MarketDataClient, key: DatasetKey, start: int, end: int, *, now: int | None = None
) -> list[Candle]:
    """All closed candles with open time in [start, end], oldest first."""
    tf = key.timeframe
    now = now_ms() if now is None else now
    start = floor_to_tf(start + tf.ms - 1, tf)  # round up to a candle boundary
    # A candle is closed once ts + tf.ms <= now.
    end = min(end, floor_to_tf(now, tf) - tf.ms)
    if start > end:
        return []
    out: dict[int, Candle] = {}
    page_end = end
    while page_end >= start:
        rows = client.get_kline(
            category=key.category,
            symbol=key.symbol,
            interval=tf.bybit_interval,
            start=start,
            end=page_end,
            limit=KLINE_PAGE,
        )
        if not rows:
            break
        oldest = page_end
        for row in rows:
            c = parse_kline_row(row)
            oldest = min(oldest, c.ts)
            if start <= c.ts <= end:
                out[c.ts] = c
        log.debug("kline page", extra={"dataset": str(key), "rows": len(rows), "oldest": oldest})
        if len(rows) < KLINE_PAGE or oldest <= start:
            break
        page_end = oldest - 1
    return [out[k] for k in sorted(out)]


@dataclass
class FetchReport:
    key: DatasetKey
    new_rows: int
    info: DatasetInfo | None
    gaps: list[Gap] = field(default_factory=list)
    funding_rows: int | None = None
    instrument: Instrument | None = None


def update_dataset(
    client: MarketDataClient,
    store: MarketStore,
    key: DatasetKey,
    since: int,
    *,
    repair_gaps: bool = False,
    now: int | None = None,
) -> FetchReport:
    """Bring a dataset up to date.

    Only candles that are not stored yet are requested: those older than the
    first stored candle (when `since` is earlier) and those newer than the last.
    With `repair_gaps`, each reported gap is requested again too.
    """
    now = now_ms() if now is None else now
    tf: Timeframe = key.timeframe
    info = store.dataset_info(key)
    ranges: list[tuple[int, int]] = []
    if info is None:
        ranges.append((since, now))
    else:
        if since < info.first_ts:
            ranges.append((since, info.first_ts - tf.ms))
        ranges.append((info.last_ts + tf.ms, now))
        if repair_gaps:
            ranges.extend((g.start, g.end) for g in store.gaps(key))

    new: list[Candle] = []
    for a, b in ranges:
        new.extend(fetch_candles(client, key, a, b, now=now))

    if new:
        info = store.append_candles(key, candles_to_frame(new))
    gaps = store.gaps(key) if info else []
    log.info(
        "dataset updated",
        extra={
            "dataset": str(key),
            "new_rows": len(new),
            "rows": info.rows if info else 0,
            "gaps": len(gaps),
        },
    )
    return FetchReport(key=key, new_rows=len(new), info=info, gaps=gaps)


def update_funding(
    client: MarketDataClient,
    store: MarketStore,
    category: str,
    symbol: str,
    since: int,
    *,
    now: int | None = None,
) -> int:
    """Download funding rates newer than the last stored one. Returns total rows stored."""
    now = now_ms() if now is None else now
    existing = store.load_funding(category, symbol)
    start = int(existing["ts"].iloc[-1]) + 1 if len(existing) else since
    rates: dict[int, FundingRate] = {}
    page_end = now
    while page_end >= start:
        rows = client.get_funding_history(
            category=category,
            symbol=symbol,
            start_time=start,
            end_time=page_end,
            limit=FUNDING_PAGE,
        )
        if not rows:
            break
        oldest = page_end
        for r in rows:
            ts = int(r["fundingRateTimestamp"])
            oldest = min(oldest, ts)
            if start <= ts <= now:
                rates[ts] = FundingRate(ts=ts, rate=float(r["fundingRate"]))
        if len(rows) < FUNDING_PAGE or oldest <= start:
            break
        page_end = oldest - 1
    if not rates:
        return len(existing)
    return store.append_funding(category, symbol, (rates[k] for k in sorted(rates)))


def parse_instrument(category: str, raw: dict[str, Any]) -> Instrument:
    lot = raw.get("lotSizeFilter", {})
    price = raw.get("priceFilter", {})
    fi = raw.get("fundingInterval")
    lt = raw.get("launchTime")
    return Instrument(
        symbol=raw["symbol"],
        category=category,
        tick_size=Decimal(price["tickSize"]),
        qty_step=Decimal(lot.get("qtyStep") or lot.get("basePrecision") or "0"),
        min_order_qty=Decimal(lot.get("minOrderQty") or "0"),
        min_notional=Decimal(lot.get("minNotionalValue") or lot.get("minOrderAmt") or "0"),
        funding_interval_min=int(fi) if fi not in (None, "", 0, "0") else None,
        launch_ts=int(lt) if lt not in (None, "", "0") else None,
    )


def update_instrument(
    client: MarketDataClient, store: MarketStore, category: str, symbol: str
) -> Instrument:
    raw = client.get_instrument(category=category, symbol=symbol)
    if raw is None:
        raise LookupError(f"Bybit has no {category} instrument named {symbol}")
    inst = parse_instrument(category, raw)
    store.save_instrument(inst)
    return inst
