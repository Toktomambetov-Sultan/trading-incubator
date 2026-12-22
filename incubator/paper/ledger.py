"""A paper strategy's sub-ledger: its virtual capital, position and trades.

Several strategies share one demo account; each keeps its own ledger, built
only from the exchange executions that belong to it. Accounting matches the
backtester's SimBroker (average entry price, realised P&L on reductions,
flips close one trade and open the next), but fees and prices come from the
exchange.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any

from incubator.core.models import FillReason, Order, Position, Side, Trade

EPS = 1e-12


@dataclass
class OpenTrade:
    side: str
    entry_ts: int
    entry_qty: float = 0.0
    entry_notional: float = 0.0
    exit_qty: float = 0.0
    exit_notional: float = 0.0
    max_qty: float = 0.0
    gross: float = 0.0
    fees: float = 0.0
    funding: float = 0.0


@dataclass
class Ledger:
    symbol: str
    capital: float
    qty_step: float
    bar_ms: int
    wallet: float = math.nan  # NaN = start with the full capital
    qty: float = 0.0
    entry: float = 0.0
    stop_loss: float | None = None
    take_profit: float | None = None
    trade: OpenTrade | None = None
    realized: float = 0.0
    fees: float = 0.0
    funding: float = 0.0
    orders: list[Order] = field(default_factory=list)  # open orders, kept by the runner

    def __post_init__(self) -> None:
        if math.isnan(self.wallet):
            self.wallet = self.capital
        self._dp = max(0, -math.floor(math.log10(self.qty_step))) if self.qty_step < 1 else 0

    # ---------- AccountView ----------

    @property
    def position(self) -> Position:
        return Position(
            symbol=self.symbol,
            qty=self.qty,
            entry_price=self.entry,
            stop_loss=self.stop_loss,
            take_profit=self.take_profit,
            entry_ts=self.trade.entry_ts if (self.trade and self.qty != 0) else 0,
        )

    def equity(self, price: float) -> float:
        return self.wallet + self.qty * (price - self.entry)

    def open_orders(self) -> list[Order]:
        return [o.model_copy() for o in self.orders]

    # ---------- updates ----------

    def apply_fill(
        self, side: Side, qty: float, price: float, fee: float, ts: int, reason: FillReason
    ) -> list[Trade]:
        """Apply one execution; returns the trades it closed (0 or 1)."""
        closed: list[Trade] = []
        self.wallet -= fee
        self.fees += fee
        signed = qty if side == "buy" else -qty
        remaining, fee_left = qty, fee
        old = self.qty
        if old != 0 and math.copysign(1, signed) != math.copysign(1, old):
            closing = min(qty, abs(old))
            pnl = closing * (price - self.entry) * (1 if old > 0 else -1)
            self.wallet += pnl
            self.realized += pnl
            close_fee = fee * closing / qty if qty else 0.0
            fee_left -= close_fee
            remaining -= closing
            tr_c = self.trade or OpenTrade("long" if old > 0 else "short", ts)
            tr = tr_c
            tr.gross += pnl
            tr.fees += close_fee
            tr.exit_qty += closing
            tr.exit_notional += closing * price
            self.trade = tr
            self.qty = round(old + math.copysign(closing, signed), self._dp + 2)
            if abs(self.qty) < self.qty_step / 2:
                self.qty = 0.0
                closed.append(self._close(ts, reason))
        if remaining > EPS:
            if self.qty == 0:
                self.entry = price
                self.trade = OpenTrade("long" if signed > 0 else "short", ts)
            else:
                self.entry = (abs(self.qty) * self.entry + remaining * price) / (
                    abs(self.qty) + remaining
                )
            self.qty = round(self.qty + math.copysign(remaining, signed), self._dp + 2)
            tr_o = self.trade
            assert tr_o is not None
            tr_o.fees += fee_left
            tr = tr_o
            tr.entry_qty += remaining
            tr.entry_notional += remaining * price
            tr.max_qty = max(tr.max_qty, abs(self.qty))
        return closed

    def apply_funding(self, paid: float) -> None:
        """Funding fee from the exchange: > 0 paid, < 0 received."""
        self.wallet -= paid
        self.funding -= paid
        if self.trade:
            self.trade.funding -= paid

    def _close(self, ts: int, reason: FillReason) -> Trade:
        tr = self.trade
        assert tr is not None
        t = Trade(
            symbol=self.symbol,
            side="long" if tr.side == "long" else "short",
            entry_ts=tr.entry_ts,
            exit_ts=ts,
            qty=tr.max_qty,
            entry_price=tr.entry_notional / tr.entry_qty if tr.entry_qty else 0.0,
            exit_price=tr.exit_notional / tr.exit_qty if tr.exit_qty else 0.0,
            gross_pnl=tr.gross,
            fees=tr.fees,
            funding=tr.funding,
            net_pnl=tr.gross - tr.fees + tr.funding,
            exit_reason=reason,
            bars_held=max(0, (ts - tr.entry_ts) // self.bar_ms),
        )
        self.trade = None
        self.entry = 0.0
        self.stop_loss = self.take_profit = None
        return t

    # ---------- persistence ----------

    def to_state(self) -> dict[str, Any]:
        d = asdict(self)
        d["orders"] = [o.model_dump() for o in self.orders]
        return d

    @classmethod
    def from_state(cls, d: dict[str, Any]) -> Ledger:
        d = dict(d)
        trade = d.pop("trade", None)
        orders = d.pop("orders", [])
        led = cls(**d)
        led.trade = OpenTrade(**trade) if trade else None
        led.orders = [Order.model_validate(o) for o in orders]
        return led
