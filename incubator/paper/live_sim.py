"""SimExchange fed with real Bybit public market data: a dry run of paper
trading without any API key. Candles and the instrument rules come from the
public REST API, closed candles from the public kline WebSocket; orders fill
inside this process at the last close (market) or when a later close crosses
them (limits, stops)."""

from __future__ import annotations

from typing import Any

import pandas as pd
from pybit.unified_trading import WebSocket

from incubator.core.models import DatasetKey, Instrument
from incubator.core.timeframes import Timeframe
from incubator.data import downloader
from incubator.data.bybit_client import BybitMarketClient
from incubator.data.store import candles_to_frame
from incubator.paper.exchange import BarCallback, ExchangeError, NudgeCallback
from incubator.paper.sim_exchange import SimExchange


class LiveDataSimExchange(SimExchange):
    def __post_init__(self) -> None:
        super().__post_init__()
        self.name = "simulated (live public data)"
        self._public = BybitMarketClient()
        self._ws: WebSocket | None = None

    def get_instrument(self, symbol: str) -> Instrument:
        if symbol not in self.instruments:
            raw = self._public.get_instrument(category="linear", symbol=symbol)
            if raw is None:
                raise ExchangeError(f"unknown symbol {symbol}")
            self.instruments[symbol] = downloader.parse_instrument("linear", raw)
        return self.instruments[symbol]

    def get_candles(self, symbol: str, tf: Timeframe, start: int, end: int) -> pd.DataFrame:
        key = DatasetKey(category="linear", symbol=symbol, timeframe=tf)
        df = candles_to_frame(downloader.fetch_candles(self._public, key, start, end))
        if len(df):
            self.set_price(symbol, float(df["close"].iloc[-1]), int(df["ts"].iloc[-1]) + tf.ms)
        return df

    def stream(
        self, bars: list[tuple[str, Timeframe]], on_bar: BarCallback, on_nudge: NudgeCallback
    ) -> None:
        super().stream(bars, on_bar, on_nudge)
        ws = WebSocket(testnet=False, channel_type="linear")
        topics = {f"kline.{tf.bybit_interval}.{s}": (s, tf) for s, tf in bars}

        def kline(msg: dict[str, Any]) -> None:
            st = topics.get(msg.get("topic", ""))
            if st is None:
                return
            for k in msg.get("data") or []:
                if k.get("confirm"):
                    self.emit_bar(
                        st[0],
                        st[1],
                        {
                            "ts": float(k["start"]),
                            "open": float(k["open"]),
                            "high": float(k["high"]),
                            "low": float(k["low"]),
                            "close": float(k["close"]),
                            "volume": float(k["volume"]),
                            "turnover": float(k["turnover"]),
                        },
                    )

        for s, tf in bars:
            ws.kline_stream(interval=tf.bybit_interval, symbol=s, callback=kline)
        self._ws = ws

    def close(self) -> None:
        super().close()
        if self._ws is not None:
            self._ws.exit()
            self._ws = None
