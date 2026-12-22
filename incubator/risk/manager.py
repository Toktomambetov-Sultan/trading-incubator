"""Risk manager: every intent from a paper strategy passes through here before
anything is sent to the exchange.

Per-strategy limits (config `risk:`):
- max position notional as a share of the allocated capital, and max leverage
  (notional / the strategy's current equity);
- max orders per minute;
- every position must carry a stop-loss on the right side of the price;
- daily loss limit (pause until the next UTC day) and max drawdown (retire).
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from incubator.core.config import RiskConfig
from incubator.core.models import OrderIntent, StopsIntent
from incubator.paper.ledger import Ledger

EPS = 1e-9


@dataclass(frozen=True)
class LimitBreach:
    action: Literal["pause", "retire"]
    reason: str


class RiskManager:
    def __init__(self, cfg: RiskConfig, clock: Callable[[], float] = time.time) -> None:
        self.cfg = cfg
        self.clock = clock
        self._sent: deque[float] = deque()

    def _rate_ok(self) -> bool:
        now = self.clock()
        while self._sent and now - self._sent[0] > 60:
            self._sent.popleft()
        return len(self._sent) < self.cfg.max_orders_per_minute

    def record_order(self) -> None:
        self._sent.append(self.clock())

    def check_order(self, it: OrderIntent, led: Ledger, price: float) -> str | None:
        """None if the order may be sent, else the reason it is rejected."""
        if not self._rate_ok():
            return f"more than {self.cfg.max_orders_per_minute} orders in a minute"
        px = it.price or price
        signed = it.qty if it.side == "buy" else -it.qty
        if it.reduce_only:
            if led.qty == 0 or signed * led.qty > 0:
                return "reduce-only order does not reduce the position"
            return None
        new = led.qty + signed
        notional = abs(new) * px
        if notional > self.cfg.max_position_pct * led.capital + EPS:
            return (
                f"position {notional:.2f} USDT exceeds {self.cfg.max_position_pct:.0%} of the "
                f"allocated {led.capital:.2f}"
            )
        eq = led.equity(price)
        if eq <= 0 or notional > self.cfg.max_leverage * eq + EPS:
            return (
                f"position {notional:.2f} USDT exceeds {self.cfg.max_leverage:g}x equity {eq:.2f}"
            )
        if self.cfg.require_stop_loss and abs(new) > EPS:
            same_dir = led.qty * new > 0
            sl = it.stop_loss if it.stop_loss is not None else (led.stop_loss if same_dir else None)
            if sl is None:
                return "order leaves a position without a stop-loss"
            if (new > 0 and sl >= px) or (new < 0 and sl <= px):
                return f"stop-loss {sl} is on the wrong side of the price {px}"
        return None

    def check_stops(self, it: StopsIntent, led: Ledger, price: float) -> str | None:
        if led.qty == 0:
            return "no open position"
        if self.cfg.require_stop_loss and it.stop_loss is None:
            return "removing the stop-loss of an open position is not allowed"
        sl = it.stop_loss
        if sl is not None and ((led.qty > 0 and sl >= price) or (led.qty < 0 and sl <= price)):
            return f"stop-loss {sl} is on the wrong side of the price {price}"
        return None

    def check_limits(self, equity: float, day_start: float, peak: float) -> LimitBreach | None:
        if peak > 0 and equity <= peak * (1 - self.cfg.max_drawdown):
            return LimitBreach(
                "retire",
                f"drawdown {1 - equity / peak:.1%} hit the {self.cfg.max_drawdown:.0%} limit",
            )
        if day_start > 0 and equity <= day_start * (1 - self.cfg.daily_loss_limit):
            return LimitBreach(
                "pause",
                f"daily loss {1 - equity / day_start:.1%} hit the "
                f"{self.cfg.daily_loss_limit:.0%} limit",
            )
        return None
