from decimal import Decimal
from pathlib import Path

import pytest

from incubator.core.models import DatasetKey
from incubator.core.timeframes import Timeframe
from incubator.data.downloader import (
    KLINE_PAGE,
    fetch_candles,
    update_dataset,
    update_funding,
    update_instrument,
)
from incubator.data.store import MarketStore
from tests.fakes import FakeMarket, synthetic_candles

TF = Timeframe.H1
KEY = DatasetKey(category="linear", symbol="BTCUSDT", timeframe=TF)
T0 = 1_640_995_200_000  # 2022-01-01T00:00Z


@pytest.fixture
def store(tmp_path: Path) -> MarketStore:
    return MarketStore(tmp_path / "data")


def market_with(count: int) -> tuple[FakeMarket, int]:
    """Fake market holding `count` candles from T0; returns it and a `now` that
    falls inside the last candle (so that candle is still forming)."""
    m = FakeMarket()
    m.add_klines("BTCUSDT", TF, synthetic_candles(T0, count, TF))
    now = T0 + (count - 1) * TF.ms + TF.ms // 2
    return m, now


def test_paginates_backwards_and_drops_forming_candle() -> None:
    m, now = market_with(2500)
    candles = fetch_candles(m, KEY, T0, now, now=now)
    assert len(candles) == 2499  # the last one is still forming
    assert [c.ts for c in candles] == [T0 + i * TF.ms for i in range(2499)]
    assert len(m.kline_calls) == 3
    assert all(c["limit"] == KLINE_PAGE for c in m.kline_calls)
    # pages move strictly backwards
    ends = [c["end"] for c in m.kline_calls]
    assert ends == sorted(ends, reverse=True)


def test_exact_page_multiple_stops() -> None:
    m, now = market_with(2001)  # 2000 closed candles
    candles = fetch_candles(m, KEY, T0, now, now=now)
    assert len(candles) == 2000
    assert len(m.kline_calls) == 2


def test_since_before_listing() -> None:
    m, now = market_with(50)
    candles = fetch_candles(m, KEY, T0 - 100 * TF.ms, now, now=now)
    assert len(candles) == 49


def test_unaligned_start_rounds_up() -> None:
    m, now = market_with(10)
    candles = fetch_candles(m, KEY, T0 + 1, now, now=now)
    assert candles[0].ts == T0 + TF.ms


def test_initial_then_incremental(store: MarketStore) -> None:
    m, now = market_with(1500)
    r1 = update_dataset(m, store, KEY, since=T0, now=now)
    assert r1.new_rows == 1499
    assert r1.gaps == []
    assert r1.info is not None and r1.info.rows == 1499

    # nothing new: one request, nothing stored
    m.kline_calls.clear()
    r2 = update_dataset(m, store, KEY, since=T0, now=now)
    assert r2.new_rows == 0
    assert len(m.kline_calls) <= 1

    # 10 more hours pass: only the new candles are requested
    m.add_klines("BTCUSDT", TF, synthetic_candles(T0 + 1500 * TF.ms, 10, TF, price=900))
    m.kline_calls.clear()
    later = now + 10 * TF.ms
    r3 = update_dataset(m, store, KEY, since=T0, now=later)
    assert r3.new_rows == 10
    assert all(c["start"] >= T0 + 1499 * TF.ms for c in m.kline_calls)
    assert r3.info is not None and r3.info.rows == 1509
    df = store.load_candles(KEY)
    assert df["ts"].is_monotonic_increasing and df["ts"].is_unique


def test_forming_candle_becomes_closed_later(store: MarketStore) -> None:
    m, now = market_with(5)
    update_dataset(m, store, KEY, since=T0, now=now)
    forming_ts = T0 + 4 * TF.ms
    assert store.last_candle_ts(KEY) == forming_ts - TF.ms
    r = update_dataset(m, store, KEY, since=T0, now=now + TF.ms)
    assert r.new_rows == 1
    assert store.last_candle_ts(KEY) == forming_ts


def test_backfill_when_since_moves_earlier(store: MarketStore) -> None:
    m, now = market_with(100)
    update_dataset(m, store, KEY, since=T0 + 50 * TF.ms, now=now)
    m.kline_calls.clear()
    r = update_dataset(m, store, KEY, since=T0, now=now)
    assert r.new_rows == 50
    assert r.info is not None and r.info.first_ts == T0


def test_gaps_reported_and_repaired(store: MarketStore) -> None:
    m, now = market_with(100)
    holed = FakeMarket()
    rows = synthetic_candles(T0, 100, TF)
    holed.add_klines("BTCUSDT", TF, rows[:40] + rows[45:])
    r = update_dataset(holed, store, KEY, since=T0, now=now)
    assert len(r.gaps) == 1 and r.gaps[0].missing == 5
    assert r.info is not None and r.info.missing == 5

    r2 = update_dataset(m, store, KEY, since=T0, now=now, repair_gaps=True)
    assert r2.gaps == []
    assert r2.new_rows == 5


def test_funding_pagination_and_incremental(store: MarketStore) -> None:
    m = FakeMarket()
    eight_h = 8 * 3_600_000
    m.funding["BTCUSDT"] = [
        {
            "symbol": "BTCUSDT",
            "fundingRate": "0.0001",
            "fundingRateTimestamp": str(T0 + i * eight_h),
        }
        for i in range(450)
    ]
    now = T0 + 450 * eight_h
    assert update_funding(m, store, "linear", "BTCUSDT", since=T0, now=now) == 450
    assert len(m.funding_calls) == 3
    m.funding["BTCUSDT"].append(
        {"symbol": "BTCUSDT", "fundingRate": "-0.0002", "fundingRateTimestamp": str(now)}
    )
    m.funding_calls.clear()
    assert update_funding(m, store, "linear", "BTCUSDT", since=T0, now=now + 1) == 451
    assert len(m.funding_calls) == 1
    df = store.load_funding("linear", "BTCUSDT")
    assert df["rate"].iloc[-1] == pytest.approx(-0.0002)


def test_instrument_saved(store: MarketStore) -> None:
    m = FakeMarket()
    m.instruments["BTCUSDT"] = {
        "symbol": "BTCUSDT",
        "launchTime": "1585526400000",
        "fundingInterval": 480,
        "priceFilter": {"tickSize": "0.10"},
        "lotSizeFilter": {"qtyStep": "0.001", "minOrderQty": "0.001", "minNotionalValue": "5"},
    }
    inst = update_instrument(m, store, "linear", "BTCUSDT")
    assert inst.tick_size == Decimal("0.10")
    assert store.get_instrument("linear", "BTCUSDT") == inst
    with pytest.raises(LookupError):
        update_instrument(m, store, "linear", "NOPEUSDT")
