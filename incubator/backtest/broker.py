"""SimBroker: simulated Bybit linear-perpetual account, one symbol, one-way mode.

Fill model (all orders are decided on a closed bar t and act from bar t+1):

- Market orders fill at the open of the next bar, plus slippage, as taker.
- Inside a bar, price is assumed to move open -> low -> high -> close when the
  bar closes at or above its open, and open -> high -> low -> close otherwise.
  Limit orders, stop-loss, take-profit and liquidation trigger in the order the
  price reaches them along that path. At the same price, liquidation comes
  first, then stop-loss, then take-profit, then limit orders.
- A limit order rests on the book. It fills at its price as maker when touched.
  If it is already marketable at the open of its first bar, it fills as taker
  at the open (with slippage, never worse than its limit).
- Stop-loss, take-profit and liquidation are market orders when triggered:
  they fill at the trigger price, or at the open if price gapped past it,
  plus slippage, as taker.
- Funding: at each funding time the position held pays (long, positive rate)
  or receives qty * mark * rate, with mark = the open of the bar at that time.
- Quantities are rounded down to the qty step; prices to the tick size. Orders
  below the minimum quantity or notional, or that would need more margin than
  the equity covers at the chosen leverage, are rejected.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Literal

from incubator.backtest.config import BacktestConfig
from incubator.core.models import (
    CancelIntent,
    Fill,
    FillReason,
    Instrument,
    Intent,
    Order,
    OrderIntent,
    Position,
    Side,
    StopsIntent,
    Trade,
)

EPS = 1e-12


def _decimals(step: float) -> int:
    s = f"{step:.12f}".rstrip("0")
    return len(s.split(".")[1]) if "." in s else 0


@dataclass
class _OpenTrade:
    side: Literal["long", "short"]
    entry_ts: int
    entry_bar: int
    entry_qty: float = 0.0
    entry_notional: float = 0.0
    exit_qty: float = 0.0
    exit_notional: float = 0.0
    max_qty: float = 0.0
    gross: float = 0.0
    fees: float = 0.0
    funding: float = 0.0


@dataclass
class _Pending:
    order: Order
    first_bar: bool = True  # True until the order has lived through one bar


@dataclass
class _Trigger:
    kind: Literal["liquidation", "stop_loss", "take_profit", "limit"]
    direction: Literal["up", "down"]  # hit when price >= level (up) or <= level (down)
    level: float
    pending: _Pending | None = None

    @property
    def priority(self) -> int:
        return {"liquidation": 0, "stop_loss": 1, "take_profit": 2, "limit": 3}[self.kind]


@dataclass
class SimBroker:
    symbol: str
    instrument: Instrument
    cfg: BacktestConfig
    wallet: float = 0.0
    fills: list[Fill] = field(default_factory=list)
    trades: list[Trade] = field(default_factory=list)
    rejected: list[Order] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.wallet = self.cfg.initial_capital
        self._qty = 0.0
        self._entry = 0.0
        self._sl: float | None = None
        self._tp: float | None = None
        self._pending: list[_Pending] = []
        self._trade: _OpenTrade | None = None
        self._seq = 0
        self._bar = -1
        self._ts = 0
        self.tick = float(self.instrument.tick_size)
        self.step = float(self.instrument.qty_step)
        self._tick_dp = _decimals(self.tick)
        self._step_dp = _decimals(self.step)

    # ---------- AccountView ----------

    @property
    def position(self) -> Position:
        return Position(
            symbol=self.symbol,
            qty=self._qty,
            entry_price=self._entry,
            stop_loss=self._sl,
            take_profit=self._tp,
            entry_ts=self._trade.entry_ts if (self._trade and self._qty != 0) else 0,
        )

    @property
    def qty(self) -> float:
        return self._qty

    def equity(self, price: float) -> float:
        return self.wallet + self._qty * (price - self._entry)

    def open_orders(self) -> list[Order]:
        return [p.order.model_copy() for p in self._pending]

    # ---------- rounding ----------

    def round_qty(self, q: float) -> float:
        return round(math.floor(q / self.step + 1e-9) * self.step, self._step_dp)

    def round_price(self, p: float) -> float:
        return round(round(p / self.tick) * self.tick, self._tick_dp)

    # ---------- intents (decided at the close of bar `bar`) ----------

    def submit(self, intents: list[Intent], ts: int, bar: int, ref_price: float) -> None:
        self._ts, self._bar = ts, bar
        for it in intents:
            if isinstance(it, CancelIntent):
                self._cancel(it.order_id)
            elif isinstance(it, StopsIntent):
                if self._qty != 0:
                    self._sl = self.round_price(it.stop_loss) if it.stop_loss else None
                    self._tp = self.round_price(it.take_profit) if it.take_profit else None
            elif isinstance(it, OrderIntent):
                self._place(it, ts, ref_price)
            else:  # pragma: no cover - guarded by typing
                raise TypeError(f"unknown intent {it!r}")

    def _place(self, it: OrderIntent, ts: int, ref_price: float) -> None:
        self._seq += 1
        order = Order(
            id=f"o{self._seq}",
            symbol=self.symbol,
            side=it.side,
            type=it.type,
            qty=self.round_qty(it.qty),
            price=self.round_price(it.price) if it.price else None,
            stop_loss=self.round_price(it.stop_loss) if it.stop_loss else None,
            take_profit=self.round_price(it.take_profit) if it.take_profit else None,
            reduce_only=it.reduce_only,
            tag=it.tag,
            created_ts=ts,
        )
        price = order.price or ref_price
        if order.qty < float(self.instrument.min_order_qty) - EPS or order.qty <= 0:
            return self._reject(order, f"qty {order.qty} below minimum")
        if not order.reduce_only and order.qty * price < float(self.instrument.min_notional) - EPS:
            return self._reject(order, f"notional {order.qty * price:.2f} below minimum")
        self._pending.append(_Pending(order))

    def _cancel(self, order_id: str | None) -> None:
        keep = []
        for p in self._pending:
            if order_id is None or p.order.id == order_id:
                p.order.status = "cancelled"
            else:
                keep.append(p)
        self._pending = keep

    def _reject(self, order: Order, reason: str) -> None:
        order.status = "rejected"
        order.reject_reason = reason
        self.rejected.append(order)

    # ---------- funding ----------

    def apply_funding(self, rate: float, mark: float) -> None:
        if self._qty == 0:
            return
        payment = self._qty * mark * rate  # > 0: we pay
        self.wallet -= payment
        if self._trade:
            self._trade.funding -= payment

    # ---------- bar processing ----------

    def process_bar(
        self, bar: int, ts: int, o: float, h: float, low: float, c: float
    ) -> list[Fill]:
        """Execute everything that happens during bar `bar`. Returns its fills."""
        self._bar, self._ts = bar, ts
        start = len(self.fills)

        # 1. Market orders at the open, in the order they were placed.
        for p in [p for p in self._pending if p.order.type == "market"]:
            self._pending.remove(p)
            px = o + self._slip(p.order.side)
            self._execute_order(p.order, px, "taker")

        # 2. Walk the intrabar path.
        path = [o, low, h, c] if c >= o else [o, h, low, c]
        seg, cur, at_open = 0, o, True
        for _ in range(1000):
            triggers = self._triggers()
            if not triggers:
                break
            hit = self._first_hit(triggers, cur, path[seg + 1] if seg < 3 else None, at_open)
            if hit is None:
                if seg >= 2:
                    break
                seg += 1
                cur = path[seg]
                at_open = False
                continue
            trig, level, gapped = hit
            self._execute_trigger(trig, level, gapped, at_open)
            cur = level
            at_open = at_open and gapped

        for p in self._pending:
            p.first_bar = False
        return self.fills[start:]

    def _first_hit(
        self, triggers: list[_Trigger], cur: float, nxt: float | None, at_open: bool
    ) -> tuple[_Trigger, float, bool] | None:
        # Already satisfied at the current point (a gap at the open, or a level
        # set mid-bar that price has already passed): executes at the current price.
        ready = [
            t
            for t in triggers
            if (t.direction == "down" and cur <= t.level + EPS)
            or (t.direction == "up" and cur >= t.level - EPS)
        ]
        if ready:
            return min(ready, key=lambda t: t.priority), cur, True
        if nxt is None:
            return None
        best: tuple[float, int, _Trigger] | None = None
        for t in triggers:
            if t.direction == "down" and nxt <= t.level < cur:
                dist = cur - t.level
            elif t.direction == "up" and cur < t.level <= nxt:
                dist = t.level - cur
            else:
                continue
            key = (dist, t.priority, t)
            if best is None or (key[0], key[1]) < (best[0], best[1]):
                best = key
        if best is None:
            return None
        return best[2], best[2].level, False

    def _triggers(self) -> list[_Trigger]:
        out: list[_Trigger] = []
        q = self._qty
        if q != 0:
            liq = self._liquidation_price()
            if liq is not None:
                out.append(_Trigger("liquidation", "down" if q > 0 else "up", liq))
            if self._sl is not None:
                out.append(_Trigger("stop_loss", "down" if q > 0 else "up", self._sl))
            if self._tp is not None:
                out.append(_Trigger("take_profit", "up" if q > 0 else "down", self._tp))
        for p in self._pending:
            if p.order.type == "limit" and p.order.price is not None:
                d: Literal["up", "down"] = "down" if p.order.side == "buy" else "up"
                out.append(_Trigger("limit", d, p.order.price, p))
        return out

    def _liquidation_price(self) -> float | None:
        """Price at which equity falls to the maintenance margin."""
        q, mmr = self._qty, self.cfg.maintenance_margin_rate
        denom = q - mmr * abs(q)
        if denom == 0:
            return None
        p = (q * self._entry - self.wallet) / denom
        return p if p > 0 else None

    def _slip(self, side: Side) -> float:
        s = self.cfg.slippage_ticks * self.tick
        return s if side == "buy" else -s

    def _execute_trigger(self, t: _Trigger, level: float, gapped: bool, at_open: bool) -> None:
        if t.kind == "limit":
            assert t.pending is not None
            p = t.pending
            self._pending.remove(p)
            o = p.order
            assert o.price is not None
            if gapped and at_open and p.first_bar:
                # Marketable when it reached the book: taker at the open.
                px = level + self._slip(o.side)
                px = min(px, o.price) if o.side == "buy" else max(px, o.price)
                self._execute_order(o, px, "taker")
            else:
                self._execute_order(o, level if gapped else o.price, "maker")
            return
        side: Side = "sell" if self._qty > 0 else "buy"
        px = level + self._slip(side)
        reason: FillReason = t.kind
        self._fill(side, abs(self._qty), px, "taker", reason, None)

    def _execute_order(self, o: Order, px: float, liquidity: Literal["maker", "taker"]) -> None:
        qty = o.qty
        signed = qty if o.side == "buy" else -qty
        if o.reduce_only:
            if self._qty == 0 or math.copysign(1, signed) == math.copysign(1, self._qty):
                o.status = "cancelled"
                return
            qty = min(qty, abs(self._qty))
            signed = math.copysign(qty, signed)
        new_qty = self._qty + signed
        if abs(new_qty) > abs(self._qty) + EPS or (new_qty * self._qty < 0):
            fee = qty * px * (self.cfg.taker if liquidity == "taker" else self.cfg.maker)
            needed = abs(new_qty) * px / self.cfg.leverage
            if needed > self.equity(px) - fee + EPS:
                return self._reject(o, "insufficient margin")
        o.status = "filled"
        self._fill(o.side, qty, px, liquidity, "order", o)

    def _fill(
        self,
        side: Side,
        qty: float,
        px: float,
        liquidity: Literal["maker", "taker"],
        reason: FillReason,
        order: Order | None,
    ) -> None:
        fee = qty * px * (self.cfg.taker if liquidity == "taker" else self.cfg.maker)
        self.wallet -= fee
        signed = qty if side == "buy" else -qty
        old = self._qty
        remaining = qty
        fee_left = fee

        if old != 0 and math.copysign(1, signed) != math.copysign(1, old):
            closing = min(qty, abs(old))
            pnl = closing * (px - self._entry) * (1 if old > 0 else -1)
            self.wallet += pnl
            close_fee = fee * closing / qty
            fee_left -= close_fee
            remaining -= closing
            tr = self._trade
            assert tr is not None
            tr.gross += pnl
            tr.fees += close_fee
            tr.exit_qty += closing
            tr.exit_notional += closing * px
            self._qty = round(old + math.copysign(closing, signed), self._step_dp)
            if abs(self._qty) < self.step / 2:
                self._qty = 0.0
                self._close_trade(reason)
        if remaining > EPS:
            if self._qty == 0:
                self._entry = px
                self._sl = self._tp = None
                self._trade = _OpenTrade(
                    side="long" if signed > 0 else "short", entry_ts=self._ts, entry_bar=self._bar
                )
            else:
                self._entry = (abs(self._qty) * self._entry + remaining * px) / (
                    abs(self._qty) + remaining
                )
            self._qty = round(self._qty + math.copysign(remaining, signed), self._step_dp)
            tr = self._trade
            assert tr is not None
            tr.fees += fee_left
            tr.entry_qty += remaining
            tr.entry_notional += remaining * px
            tr.max_qty = max(tr.max_qty, abs(self._qty))
        if self._qty != 0 and order is not None and signed * self._qty > 0:
            if order.stop_loss is not None:
                self._sl = order.stop_loss
            if order.take_profit is not None:
                self._tp = order.take_profit
        self.fills.append(
            Fill(
                order_id=order.id if order else None,
                ts=self._ts,
                symbol=self.symbol,
                side=side,
                qty=qty,
                price=px,
                fee=fee,
                liquidity=liquidity,
                reason=reason,
            )
        )

    def _close_trade(self, reason: FillReason) -> None:
        tr = self._trade
        assert tr is not None
        self.trades.append(
            Trade(
                symbol=self.symbol,
                side=tr.side,
                entry_ts=tr.entry_ts,
                exit_ts=self._ts,
                qty=tr.max_qty,
                entry_price=tr.entry_notional / tr.entry_qty,
                exit_price=tr.exit_notional / tr.exit_qty,
                gross_pnl=tr.gross,
                fees=tr.fees,
                funding=tr.funding,
                net_pnl=tr.gross - tr.fees + tr.funding,
                exit_reason=reason,
                bars_held=self._bar - tr.entry_bar,
            )
        )
        self._trade = None
        self._entry = 0.0
        self._sl = self._tp = None

    def close_position(self, price: float, ts: int, bar: int) -> None:
        """Close whatever is open at `price` (end of the backtest)."""
        self._ts, self._bar = ts, bar
        self._pending.clear()
        if self._qty != 0:
            side: Side = "sell" if self._qty > 0 else "buy"
            self._fill(side, abs(self._qty), price + self._slip(side), "taker", "end", None)
