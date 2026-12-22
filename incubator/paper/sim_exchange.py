"""In-memory exchange implementing the ExchangeAdapter interface.

Used by the tests and by `incubator paper start --simulate` (a dry run with
no keys). Behaviour mirrors the Bybit demo rules the runner relies on:
unique link ids (reuse raises DuplicateOrderError), one-way positions with
position-level stop-loss / take-profit, reduce-only orders, exchange-created
stop/TP closes with an empty link id.

Fault injection for tests: `fail_next` (errors raised by the next calls),
`fail_calls` (errors raised by the next calls of one method) and
`lose_next_response` (the order is placed, but the caller gets a transient
error, as on a network timeout).
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from decimal import Decimal

import pandas as pd

from incubator.core.models import Instrument
from incubator.core.timeframes import Timeframe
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

TAKER, MAKER = 0.00055, 0.0002


@dataclass
class _Pos:
    qty: float = 0.0
    entry: float = 0.0
    sl: float | None = None
    tp: float | None = None


@dataclass
class SimExchange:
    instruments: dict[str, Instrument] = field(default_factory=dict)
    candles: dict[tuple[str, Timeframe], pd.DataFrame] = field(default_factory=dict)
    read_only: bool = False
    can_withdraw: bool = False
    name: str = "sim"

    def __post_init__(self) -> None:
        self.prices: dict[str, float] = {}
        self.now = 0
        self.orders: dict[str, ExOrder] = {}
        self.order_meta: dict[str, OrderRequest] = {}
        self.positions: dict[str, _Pos] = {}
        self.fills: list[ExFill] = []
        self.fail_next: list[ExchangeError] = []
        self.fail_calls: dict[str, list[ExchangeError]] = {}  # method name -> errors to raise
        self.lose_next_response = False
        self.calls: list[str] = []
        self.leverage: dict[str, float] = {}
        self._seq = 0
        self._lock = threading.RLock()
        self._on_bar: BarCallback | None = None
        self._on_nudge: NudgeCallback | None = None

    # ---------- helpers ----------

    def _next_id(self) -> int:
        self._seq += 1
        return self._seq

    def __getstate__(self) -> dict[str, object]:
        # picklable (the crash drill keeps the exchange in a file): no lock, no callbacks
        state = self.__dict__.copy()
        for k in ("_lock", "_on_bar", "_on_nudge"):
            state.pop(k, None)
        return state

    def __setstate__(self, state: dict[str, object]) -> None:
        self.__dict__.update(state)
        self._lock = threading.RLock()
        self._on_bar = self._on_nudge = None

    def _enter(self, name: str) -> None:
        self.calls.append(name)
        if self.fail_calls.get(name):
            raise self.fail_calls[name].pop(0)
        if self.fail_next:
            raise self.fail_next.pop(0)

    def _pos(self, s: str) -> _Pos:
        return self.positions.setdefault(s, _Pos())

    def _round_qty(self, s: str, q: float) -> float:
        step = self.instruments[s].qty_step
        return float((Decimal(str(q)) // step) * step)

    def _fill(
        self, s: str, side: str, qty: float, px: float, maker: bool, link: str, stop_type: str = ""
    ) -> None:
        p = self._pos(s)
        signed = qty if side == "buy" else -qty
        if p.qty != 0 and p.qty * signed < 0:
            closing = min(qty, abs(p.qty))
            p.qty += closing if signed > 0 else -closing
            rest = qty - closing
            if abs(p.qty) < 1e-12:
                p.qty, p.entry, p.sl, p.tp = 0.0, 0.0, None, None
            if rest > 1e-12:
                p.qty, p.entry = (rest if signed > 0 else -rest), px
        else:
            new = p.qty + signed
            p.entry = (abs(p.qty) * p.entry + qty * px) / abs(new) if new else 0.0
            p.qty = new
        self.fills.append(
            ExFill(
                exec_id=f"e{self._next_id()}",
                link_id=link,
                symbol=s,
                side="buy" if side == "buy" else "sell",
                qty=qty,
                price=px,
                fee=qty * px * (MAKER if maker else TAKER),
                ts=self.now,
                exec_type="Trade",
                stop_type=stop_type,
            )
        )
        if self._on_nudge:
            self._on_nudge("execution")

    # ---------- test controls ----------

    def set_price(self, symbol: str, price: float, ts: int | None = None) -> None:
        """Move the market; triggers stops, take-profits and resting limit orders."""
        with self._lock:
            if ts is not None:
                self.now = ts
            self.prices[symbol] = price
            p = self._pos(symbol)
            if p.qty > 0 and p.sl is not None and price <= p.sl:
                self._fill(symbol, "sell", p.qty, p.sl, False, "", "StopLoss")
            elif p.qty < 0 and p.sl is not None and price >= p.sl:
                self._fill(symbol, "buy", -p.qty, p.sl, False, "", "StopLoss")
            elif p.qty > 0 and p.tp is not None and price >= p.tp:
                self._fill(symbol, "sell", p.qty, p.tp, False, "", "TakeProfit")
            elif p.qty < 0 and p.tp is not None and price <= p.tp:
                self._fill(symbol, "buy", -p.qty, p.tp, False, "", "TakeProfit")
            for o in list(self.orders.values()):
                if o.symbol != symbol or o.status != "open" or o.type != "limit" or o.price is None:
                    continue
                if (o.side == "buy" and price <= o.price) or (
                    o.side == "sell" and price >= o.price
                ):
                    self._execute(o, o.price, maker=True)

    def emit_bar(self, symbol: str, tf: Timeframe, bar: dict[str, float]) -> None:
        """Push a closed bar as the public kline stream would."""
        self.set_price(symbol, bar["close"], int(bar["ts"]) + tf.ms)
        if self._on_bar:
            self._on_bar(symbol, tf, bar)

    def _execute(self, o: ExOrder, px: float, maker: bool) -> None:
        req = self.order_meta[o.link_id]
        p = self._pos(o.symbol)
        qty = o.qty
        if req.reduce_only:
            if p.qty == 0 or (p.qty > 0) == (o.side == "buy"):
                o.status, o.reason = "cancelled", "reduce-only order would not reduce"
                return
            qty = min(qty, abs(p.qty))
        self._fill(o.symbol, o.side, qty, px, maker, o.link_id)
        o.status, o.filled_qty, o.avg_price = "filled", qty, px
        if not req.reduce_only and p.qty != 0:
            if req.stop_loss:
                p.sl = req.stop_loss
            if req.take_profit:
                p.tp = req.take_profit

    # ---------- adapter interface ----------

    def check_account(self) -> AccountCheck:
        self._enter("check_account")
        return AccountCheck(
            environment="demo",
            read_only=self.read_only,
            can_withdraw=self.can_withdraw,
            equity=100_000.0,
            available=100_000.0,
        )

    def get_instrument(self, symbol: str) -> Instrument:
        self._enter("get_instrument")
        if symbol not in self.instruments:
            raise ExchangeError(f"unknown symbol {symbol}")
        return self.instruments[symbol]

    def get_candles(self, symbol: str, tf: Timeframe, start: int, end: int) -> pd.DataFrame:
        self._enter("get_candles")
        df = self.candles.get((symbol, tf))
        if df is None:
            return pd.DataFrame(
                columns=["ts", "open", "high", "low", "close", "volume", "turnover"]
            )
        return df[(df["ts"] >= start) & (df["ts"] <= end)].reset_index(drop=True)

    def set_leverage(self, symbol: str, leverage: float) -> None:
        self._enter("set_leverage")
        self.leverage[symbol] = leverage

    def place_order(self, req: OrderRequest) -> ExOrder:
        with self._lock:
            self._enter("place_order")
            if req.link_id in self.orders:
                raise DuplicateOrderError("OrderLinkedID is duplicate", 110072)
            qty = self._round_qty(req.symbol, req.qty)
            o = ExOrder(
                link_id=req.link_id,
                exchange_id=f"x{self._next_id()}",
                symbol=req.symbol,
                side=req.side,
                type=req.type,
                qty=qty,
                price=req.price,
                status="open",
            )
            self.orders[req.link_id] = o
            self.order_meta[req.link_id] = req
            price = self.prices[req.symbol]
            if req.type == "market" or (
                req.price is not None
                and (
                    (req.side == "buy" and price <= req.price)
                    or (req.side == "sell" and price >= req.price)
                )
            ):
                self._execute(o, price, maker=False)
            if self.lose_next_response:
                self.lose_next_response = False
                raise ExchangeError("place_order: read timeout", None, transient=True)
            return o.model_copy()

    def get_order(self, symbol: str, link_id: str) -> ExOrder | None:
        self._enter("get_order")
        o = self.orders.get(link_id)
        return o.model_copy() if o else None

    def open_orders(self, symbol: str) -> list[ExOrder]:
        self._enter("open_orders")
        return [
            o.model_copy()
            for o in self.orders.values()
            if o.symbol == symbol and o.status == "open"
        ]

    def cancel_order(self, symbol: str, link_id: str) -> None:
        with self._lock:
            self._enter("cancel_order")
            o = self.orders.get(link_id)
            if o and o.status == "open":
                o.status = "cancelled"

    def get_positions(self, symbols: list[str]) -> list[ExPosition]:
        self._enter("get_positions")
        return [
            ExPosition(
                symbol=s,
                qty=self._pos(s).qty,
                entry_price=self._pos(s).entry,
                stop_loss=self._pos(s).sl,
                take_profit=self._pos(s).tp,
                mark_price=self.prices.get(s),
            )
            for s in symbols
        ]

    def set_stops(self, symbol: str, stop_loss: float | None, take_profit: float | None) -> None:
        self._enter("set_stops")
        p = self._pos(symbol)
        if p.qty == 0:
            raise ExchangeError("can not set tp/sl/ts for zero position", 10001)
        p.sl, p.tp = stop_loss, take_profit

    def get_fills(self, symbol: str, since_ts: int) -> list[ExFill]:
        self._enter("get_fills")
        return [f for f in self.fills if f.symbol == symbol and f.ts >= since_ts]

    def stream(
        self, bars: list[tuple[str, Timeframe]], on_bar: BarCallback, on_nudge: NudgeCallback
    ) -> None:
        self._on_bar, self._on_nudge = on_bar, on_nudge

    def close(self) -> None:
        self._on_bar = self._on_nudge = None
