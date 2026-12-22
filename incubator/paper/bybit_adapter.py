"""Bybit Demo Trading adapter (pybit, V5 API).

This is the only module that uses API keys, and only the DEMO keys: it is
constructed from Secrets.bybit_demo_key/secret and always uses pybit's
demo=True host (https://api-demo.bybit.com). There is no live code path in v1.

Facts used (Bybit V5 docs + pybit source, checked 2026-12-22):
- Demo REST host api-demo.bybit.com; demo keys work only there.
- The demo WebSocket host serves private streams only; public klines come from
  the mainnet public stream (wss://stream.bybit.com, no keys), whose market
  data is the same one demo trading uses.
- order/create: orderLinkId max 36 chars, must be unique; reuse -> 110072.
  Market orders are IOC. TP/SL with tpslMode=Full are market orders on the
  whole position. reduceOnly orders cannot carry TP/SL.
- set-leverage unchanged -> 110043; trading-stop unchanged -> 34040.
- Only trade executions count as fills; execType Funding carries funding.
- pybit raises InvalidRequestError for retCode != 0 (definite answer) and
  FailedRequestError for HTTP/network failures (the request may have landed).
"""

from __future__ import annotations

import logging
import time
from decimal import ROUND_DOWN, Decimal
from typing import Any

import pandas as pd
from pybit.exceptions import FailedRequestError, InvalidRequestError
from pybit.unified_trading import HTTP, WebSocket

from incubator.core.models import DatasetKey, Instrument
from incubator.core.timeframes import Timeframe
from incubator.data import downloader
from incubator.data.bybit_client import BybitMarketClient
from incubator.data.store import candles_to_frame
from incubator.paper.exchange import (
    AccountCheck,
    BarCallback,
    DuplicateOrderError,
    ExchangeError,
    ExFill,
    ExOrder,
    ExPosition,
    NudgeCallback,
    OrderRequest,
)

log = logging.getLogger(__name__)

DEMO_HOST = "https://api-demo.bybit.com"
CATEGORY = "linear"
TRANSIENT_CODES = {10000, 10002, 10006, 10016, 10018}
NOT_MODIFIED = {110043, 34040, 110025}
MAX_FILL_WINDOW_MS = 7 * 24 * 3_600_000 - 60_000  # execution/list allows 7 days

_STATUS = {
    "New": "open",
    "PartiallyFilled": "open",
    "Untriggered": "open",
    "Triggered": "open",
    "Filled": "filled",
    "Cancelled": "cancelled",
    "PartiallyFilledCanceled": "cancelled",
    "Deactivated": "cancelled",
    "Rejected": "rejected",
}


def _f(v: Any) -> float | None:
    if v in (None, "", "0", 0):
        return None
    return float(v)


def _num(v: Any) -> float:
    return float(v) if v not in (None, "") else 0.0


class BybitDemoAdapter:
    name = "bybit-demo"

    def __init__(self, api_key: str, api_secret: str, *, timeout: float = 10, max_retries: int = 3):
        if not api_key or not api_secret:
            raise ValueError("BYBIT_DEMO_KEY and BYBIT_DEMO_SECRET must be set in .env")
        self._key, self._secret = api_key, api_secret
        self._http = HTTP(
            demo=True,
            testnet=False,
            api_key=api_key,
            api_secret=api_secret,
            timeout=timeout,
            max_retries=max_retries,
            retry_delay=2,
            force_retry=True,  # safe for orders: a resent order hits the unique link id
            log_requests=False,  # would log signed headers
        )
        if self._http.endpoint != DEMO_HOST:  # belt and braces: never anything but demo
            raise RuntimeError(
                f"refusing to use {self._http.endpoint}: only {DEMO_HOST} is allowed"
            )
        self._public = BybitMarketClient()  # keyless mainnet public data (candles, rules)
        self._instruments: dict[str, Instrument] = {}
        self._ws: list[WebSocket] = []

    # ---------- plumbing ----------

    def _call(self, method: str, **params: Any) -> dict[str, Any]:
        try:
            r: dict[str, Any] = getattr(self._http, method)(**params)
            return r.get("result") or {}
        except InvalidRequestError as e:
            code = int(e.status_code) if str(e.status_code).isdigit() else None
            if code in NOT_MODIFIED:
                return {}
            if code == 110072:
                raise DuplicateOrderError(e.message, code) from None
            raise ExchangeError(
                f"{method}: {e.message}", code, transient=code in TRANSIENT_CODES
            ) from None
        except FailedRequestError as e:
            raise ExchangeError(f"{method}: {e.message}", None, transient=True) from None
        except Exception as e:  # network errors that escaped pybit
            raise ExchangeError(f"{method}: {type(e).__name__}", None, transient=True) from None

    def _fmt_qty(self, symbol: str, q: float) -> str:
        step = self.get_instrument(symbol).qty_step
        return str(Decimal(str(q)).quantize(step, rounding=ROUND_DOWN))

    def _fmt_price(self, symbol: str, p: float) -> str:
        tick = self.get_instrument(symbol).tick_size
        return str((Decimal(str(p)) / tick).to_integral_value() * tick)

    # ---------- account ----------

    def check_account(self) -> AccountCheck:
        info = self._call("get_api_key_information")
        perms = info.get("permissions") or {}
        wallet = perms.get("Wallet") or []
        bal = self._call("get_wallet_balance", accountType="UNIFIED")
        acct = (bal.get("list") or [{}])[0]
        return AccountCheck(
            environment="demo",  # demo keys only authenticate on the demo host
            read_only=int(info.get("readOnly", 1)) == 1,
            can_withdraw="Withdraw" in wallet,
            equity=_num(acct.get("totalEquity")),
            available=_num(acct.get("totalAvailableBalance")),
        )

    def get_instrument(self, symbol: str) -> Instrument:
        if symbol not in self._instruments:
            raw = self._public.get_instrument(category=CATEGORY, symbol=symbol)
            if raw is None:
                raise ExchangeError(f"unknown symbol {symbol}")
            self._instruments[symbol] = downloader.parse_instrument(CATEGORY, raw)
        return self._instruments[symbol]

    def get_candles(self, symbol: str, tf: Timeframe, start: int, end: int) -> pd.DataFrame:
        key = DatasetKey(category=CATEGORY, symbol=symbol, timeframe=tf)
        return candles_to_frame(downloader.fetch_candles(self._public, key, start, end))

    def set_leverage(self, symbol: str, leverage: float) -> None:
        lev = f"{leverage:g}"
        self._call(
            "set_leverage", category=CATEGORY, symbol=symbol, buyLeverage=lev, sellLeverage=lev
        )

    # ---------- orders ----------

    def place_order(self, req: OrderRequest) -> ExOrder:
        p: dict[str, Any] = {
            "category": CATEGORY,
            "symbol": req.symbol,
            "side": "Buy" if req.side == "buy" else "Sell",
            "orderType": "Market" if req.type == "market" else "Limit",
            "qty": self._fmt_qty(req.symbol, req.qty),
            "orderLinkId": req.link_id,
            "positionIdx": 0,
        }
        if req.type == "limit":
            assert req.price is not None
            p["price"] = self._fmt_price(req.symbol, req.price)
            p["timeInForce"] = "GTC"
        if req.reduce_only:
            p["reduceOnly"] = True
        else:
            if req.stop_loss or req.take_profit:
                p["tpslMode"] = "Full"
            if req.stop_loss:
                p["stopLoss"] = self._fmt_price(req.symbol, req.stop_loss)
                p["slTriggerBy"] = "LastPrice"
            if req.take_profit:
                p["takeProfit"] = self._fmt_price(req.symbol, req.take_profit)
                p["tpTriggerBy"] = "LastPrice"
        r = self._call("place_order", **p)
        return ExOrder(
            link_id=req.link_id,
            exchange_id=str(r.get("orderId", "")),
            symbol=req.symbol,
            side=req.side,
            type=req.type,
            qty=float(p["qty"]),
            price=req.price,
            status="open",
        )

    @staticmethod
    def _order(o: dict[str, Any]) -> ExOrder:
        return ExOrder(
            link_id=o.get("orderLinkId", ""),
            exchange_id=o.get("orderId", ""),
            symbol=o.get("symbol", ""),
            side="buy" if o.get("side") == "Buy" else "sell",
            type=str(o.get("orderType", "")).lower(),
            qty=_num(o.get("qty")),
            price=_f(o.get("price")),
            status=_STATUS.get(o.get("orderStatus", ""), "open"),
            filled_qty=_num(o.get("cumExecQty")),
            avg_price=_f(o.get("avgPrice")),
            reason=o.get("rejectReason", "")
            if o.get("rejectReason") not in ("EC_NoError",)
            else "",
        )

    def get_order(self, symbol: str, link_id: str) -> ExOrder | None:
        r = self._call(
            "get_open_orders", category=CATEGORY, symbol=symbol, orderLinkId=link_id, openOnly=0
        )
        rows = r.get("list") or []
        if not rows:
            r = self._call(
                "get_order_history", category=CATEGORY, symbol=symbol, orderLinkId=link_id
            )
            rows = r.get("list") or []
        return self._order(rows[0]) if rows else None

    def open_orders(self, symbol: str) -> list[ExOrder]:
        out: list[ExOrder] = []
        cursor = ""
        while True:
            r = self._call(
                "get_open_orders",
                category=CATEGORY,
                symbol=symbol,
                openOnly=0,
                limit=50,
                cursor=cursor,
            )
            out += [self._order(o) for o in r.get("list") or []]
            cursor = r.get("nextPageCursor") or ""
            if not cursor:
                return out

    def cancel_order(self, symbol: str, link_id: str) -> None:
        try:
            self._call("cancel_order", category=CATEGORY, symbol=symbol, orderLinkId=link_id)
        except ExchangeError as e:
            if e.code in (110001, 170213):  # does not exist / already closed
                return
            raise

    # ---------- positions ----------

    def get_positions(self, symbols: list[str]) -> list[ExPosition]:
        out = []
        for s in symbols:
            r = self._call("get_positions", category=CATEGORY, symbol=s)
            for p in r.get("list") or []:
                size = _num(p.get("size"))
                side = p.get("side")
                qty = size if side == "Buy" else -size if side == "Sell" else 0.0
                out.append(
                    ExPosition(
                        symbol=s,
                        qty=qty,
                        entry_price=_num(p.get("avgPrice")),
                        stop_loss=_f(p.get("stopLoss")),
                        take_profit=_f(p.get("takeProfit")),
                        mark_price=_f(p.get("markPrice")),
                    )
                )
        return out

    def set_stops(self, symbol: str, stop_loss: float | None, take_profit: float | None) -> None:
        self._call(
            "set_trading_stop",
            category=CATEGORY,
            symbol=symbol,
            tpslMode="Full",
            positionIdx=0,
            stopLoss=self._fmt_price(symbol, stop_loss) if stop_loss else "0",
            takeProfit=self._fmt_price(symbol, take_profit) if take_profit else "0",
            slTriggerBy="LastPrice",
            tpTriggerBy="LastPrice",
        )

    def get_fills(self, symbol: str, since_ts: int) -> list[ExFill]:
        start = max(since_ts, int(time.time() * 1000) - MAX_FILL_WINDOW_MS)
        out: list[ExFill] = []
        cursor = ""
        while True:
            r = self._call(
                "get_executions",
                category=CATEGORY,
                symbol=symbol,
                startTime=start,
                limit=100,
                cursor=cursor,
            )
            for e in r.get("list") or []:
                out.append(
                    ExFill(
                        exec_id=e["execId"],
                        link_id=e.get("orderLinkId") or "",
                        symbol=e.get("symbol", symbol),
                        side="buy" if e.get("side") == "Buy" else "sell",
                        qty=_num(e.get("execQty")),
                        price=_num(e.get("execPrice")),
                        fee=_num(e.get("execFee")),
                        ts=int(e.get("execTime") or 0),
                        exec_type=e.get("execType", ""),
                        stop_type=e.get("stopOrderType") or "",
                    )
                )
            cursor = r.get("nextPageCursor") or ""
            if not cursor:
                break
        out.sort(key=lambda f: (f.ts, f.exec_id))
        return out

    # ---------- streams ----------

    def stream(
        self, bars: list[tuple[str, Timeframe]], on_bar: BarCallback, on_nudge: NudgeCallback
    ) -> None:
        public = WebSocket(testnet=False, channel_type=CATEGORY)  # keyless public market data
        by_topic = {f"kline.{tf.bybit_interval}.{s}": (s, tf) for s, tf in bars}

        def kline(msg: dict[str, Any]) -> None:
            st = by_topic.get(msg.get("topic", ""))
            if st is None:
                return
            for k in msg.get("data") or []:
                if k.get("confirm"):
                    on_bar(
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
            public.kline_stream(interval=tf.bybit_interval, symbol=s, callback=kline)
        private = WebSocket(
            testnet=False,
            demo=True,
            channel_type="private",
            api_key=self._key,
            api_secret=self._secret,
        )

        def nudge(msg: dict[str, Any]) -> None:
            on_nudge(str(msg.get("topic", "")))

        private.execution_stream(callback=nudge)
        private.order_stream(callback=nudge)
        self._ws = [public, private]

    def close(self) -> None:
        for ws in self._ws:
            try:
                ws.exit()
            except Exception:  # pragma: no cover - best effort on shutdown
                log.warning("websocket close failed", exc_info=False)
        self._ws = []
