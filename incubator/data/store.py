"""Local market-data store.

- Candles: one Parquet file per (category, symbol, timeframe):
  <dir>/candles/<category>/<symbol>/<tf>.parquet
- Funding rates: <dir>/funding/<category>/<symbol>.parquet
- Metadata (dataset coverage, instruments): SQLite at <dir>/market.db

Writes go to a temporary file first and are then renamed over the target, so a
crash never leaves a half-written Parquet file.
"""

from __future__ import annotations

import datetime as dt
import os
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import pandas as pd
from sqlalchemy import BigInteger, Integer, String, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from incubator.core.models import Candle, DatasetKey, FundingRate, Instrument
from incubator.core.timeframes import Timeframe
from incubator.data.gaps import Gap, find_gaps

CANDLE_COLUMNS = ["ts", "open", "high", "low", "close", "volume", "turnover"]
_CANDLE_DTYPES = {"ts": "int64"} | {c: "float64" for c in CANDLE_COLUMNS[1:]}


class _Base(DeclarativeBase):
    pass


class DatasetRow(_Base):
    __tablename__ = "datasets"

    category: Mapped[str] = mapped_column(String, primary_key=True)
    symbol: Mapped[str] = mapped_column(String, primary_key=True)
    timeframe: Mapped[str] = mapped_column(String, primary_key=True)
    first_ts: Mapped[int] = mapped_column(BigInteger)
    last_ts: Mapped[int] = mapped_column(BigInteger)
    rows: Mapped[int] = mapped_column(Integer)
    gaps: Mapped[int] = mapped_column(Integer)
    missing: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[int] = mapped_column(BigInteger)


class InstrumentRow(_Base):
    __tablename__ = "instruments"

    category: Mapped[str] = mapped_column(String, primary_key=True)
    symbol: Mapped[str] = mapped_column(String, primary_key=True)
    # Decimals are stored as strings to keep exact tick and lot sizes.
    tick_size: Mapped[str] = mapped_column(String)
    qty_step: Mapped[str] = mapped_column(String)
    min_order_qty: Mapped[str] = mapped_column(String)
    min_notional: Mapped[str] = mapped_column(String)
    funding_interval_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    launch_ts: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    updated_at: Mapped[int] = mapped_column(BigInteger)


@dataclass(frozen=True)
class DatasetInfo:
    key: DatasetKey
    first_ts: int
    last_ts: int
    rows: int
    gaps: int
    missing: int
    updated_at: int


def _now_ms() -> int:
    return int(dt.datetime.now(dt.UTC).timestamp() * 1000)


def _atomic_write_parquet(df: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    df.to_parquet(tmp, index=False, engine="pyarrow", compression="zstd")
    os.replace(tmp, path)


def candles_to_frame(candles: Iterable[Candle]) -> pd.DataFrame:
    rows = [c.model_dump() for c in candles]
    df = pd.DataFrame(rows, columns=CANDLE_COLUMNS)
    return df.astype(_CANDLE_DTYPES)


class MarketStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.engine = create_engine(f"sqlite:///{(self.root / 'market.db').as_posix()}")
        _Base.metadata.create_all(self.engine)

    # ---------- candles ----------

    def candle_path(self, key: DatasetKey) -> Path:
        return self.root / "candles" / key.category / key.symbol / f"{key.timeframe.value}.parquet"

    def load_candles(
        self, key: DatasetKey, start: int | None = None, end: int | None = None
    ) -> pd.DataFrame:
        """Stored candles sorted by ts; `start`/`end` are inclusive open-time bounds."""
        path = self.candle_path(key)
        if not path.exists():
            return pd.DataFrame({c: pd.Series(dtype=t) for c, t in _CANDLE_DTYPES.items()})
        filters = []
        if start is not None:
            filters.append(("ts", ">=", start))
        if end is not None:
            filters.append(("ts", "<=", end))
        df = pd.read_parquet(path, engine="pyarrow", filters=filters or None)
        return df.sort_values("ts", ignore_index=True)

    def last_candle_ts(self, key: DatasetKey) -> int | None:
        info = self.dataset_info(key)
        return info.last_ts if info else None

    def append_candles(self, key: DatasetKey, new: pd.DataFrame) -> DatasetInfo:
        """Merge `new` into the stored file (newer rows win on duplicate ts) and
        refresh the dataset's coverage metadata."""
        new = new[CANDLE_COLUMNS].astype(_CANDLE_DTYPES)
        old = self.load_candles(key)
        merged = (
            pd.concat([old, new], ignore_index=True) if len(old) else new.reset_index(drop=True)
        )
        merged = merged.drop_duplicates("ts", keep="last").sort_values("ts", ignore_index=True)
        if len(merged):
            _atomic_write_parquet(merged, self.candle_path(key))
        return self._refresh_info(key, merged)

    def gaps(self, key: DatasetKey) -> list[Gap]:
        df = self.load_candles(key)
        return find_gaps(df["ts"].to_numpy(), key.timeframe)

    def _refresh_info(self, key: DatasetKey, df: pd.DataFrame) -> DatasetInfo:
        if df.empty:
            raise ValueError(f"no candles stored for {key}")
        gaps = find_gaps(df["ts"].to_numpy(), key.timeframe)
        info = DatasetInfo(
            key=key,
            first_ts=int(df["ts"].iloc[0]),
            last_ts=int(df["ts"].iloc[-1]),
            rows=len(df),
            gaps=len(gaps),
            missing=sum(g.missing for g in gaps),
            updated_at=_now_ms(),
        )
        with Session(self.engine) as s:
            s.merge(
                DatasetRow(
                    category=key.category,
                    symbol=key.symbol,
                    timeframe=key.timeframe.value,
                    first_ts=info.first_ts,
                    last_ts=info.last_ts,
                    rows=info.rows,
                    gaps=info.gaps,
                    missing=info.missing,
                    updated_at=info.updated_at,
                )
            )
            s.commit()
        return info

    def dataset_info(self, key: DatasetKey) -> DatasetInfo | None:
        with Session(self.engine) as s:
            row = s.get(DatasetRow, (key.category, key.symbol, key.timeframe.value))
            return _info_from_row(row) if row else None

    def list_datasets(self) -> list[DatasetInfo]:
        with Session(self.engine) as s:
            rows = s.scalars(
                select(DatasetRow).order_by(
                    DatasetRow.category, DatasetRow.symbol, DatasetRow.timeframe
                )
            ).all()
            return [_info_from_row(r) for r in rows]

    # ---------- funding ----------

    def funding_path(self, category: str, symbol: str) -> Path:
        return self.root / "funding" / category / f"{symbol}.parquet"

    def load_funding(self, category: str, symbol: str) -> pd.DataFrame:
        path = self.funding_path(category, symbol)
        if not path.exists():
            return pd.DataFrame(
                {"ts": pd.Series(dtype="int64"), "rate": pd.Series(dtype="float64")}
            )
        return pd.read_parquet(path, engine="pyarrow").sort_values("ts", ignore_index=True)

    def append_funding(self, category: str, symbol: str, rates: Iterable[FundingRate]) -> int:
        new = pd.DataFrame([r.model_dump() for r in rates], columns=["ts", "rate"]).astype(
            {"ts": "int64", "rate": "float64"}
        )
        old = self.load_funding(category, symbol)
        merged = pd.concat([old, new], ignore_index=True) if len(old) else new
        merged = merged.drop_duplicates("ts", keep="last").sort_values("ts", ignore_index=True)
        if len(merged):
            _atomic_write_parquet(merged, self.funding_path(category, symbol))
        return len(merged)

    # ---------- instruments ----------

    def save_instrument(self, inst: Instrument) -> None:
        with Session(self.engine) as s:
            s.merge(
                InstrumentRow(
                    category=inst.category,
                    symbol=inst.symbol,
                    tick_size=str(inst.tick_size),
                    qty_step=str(inst.qty_step),
                    min_order_qty=str(inst.min_order_qty),
                    min_notional=str(inst.min_notional),
                    funding_interval_min=inst.funding_interval_min,
                    launch_ts=inst.launch_ts,
                    updated_at=_now_ms(),
                )
            )
            s.commit()

    def get_instrument(self, category: str, symbol: str) -> Instrument | None:
        with Session(self.engine) as s:
            r = s.get(InstrumentRow, (category, symbol))
            if r is None:
                return None
            return Instrument(
                symbol=r.symbol,
                category=r.category,
                tick_size=Decimal(r.tick_size),
                qty_step=Decimal(r.qty_step),
                min_order_qty=Decimal(r.min_order_qty),
                min_notional=Decimal(r.min_notional),
                funding_interval_min=r.funding_interval_min,
                launch_ts=r.launch_ts,
            )


def _info_from_row(r: DatasetRow) -> DatasetInfo:
    return DatasetInfo(
        key=DatasetKey(
            category=r.category,
            symbol=r.symbol,
            timeframe=Timeframe(r.timeframe),
        ),
        first_ts=r.first_ts,
        last_ts=r.last_ts,
        rows=r.rows,
        gaps=r.gaps,
        missing=r.missing,
        updated_at=r.updated_at,
    )
