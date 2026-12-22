"""Read-only view of the market and the strategy's account, handed to strategies.

History and indicators are exposed only up to the current bar. The arrays
returned are read-only NumPy views, so a strategy cannot change the data.
"""

from __future__ import annotations

import math
from typing import Protocol

import numpy as np
import pandas as pd

from incubator.core.models import Instrument, Intent, Order, OrderIntent, Position
from incubator.core.timeframes import Timeframe


class AccountView(Protocol):
    """What the context needs from a broker (SimBroker, or the paper ledger)."""

    @property
    def position(self) -> Position: ...

    @property
    def wallet(self) -> float: ...

    def equity(self, price: float) -> float: ...

    def open_orders(self) -> list[Order]: ...


def _readonly(a: np.ndarray) -> np.ndarray:
    a = np.ascontiguousarray(a, dtype="float64") if a.dtype != np.int64 else a.copy()
    a.flags.writeable = False
    return a


class Context:
    def __init__(
        self,
        *,
        symbol: str,
        timeframe: Timeframe,
        data: pd.DataFrame,
        indicators: dict[str, np.ndarray],
        instrument: Instrument,
        account: AccountView,
    ) -> None:
        self.symbol = symbol
        self.timeframe = timeframe
        self.instrument = instrument
        self._account = account
        self._ts = _readonly(data["ts"].to_numpy(dtype="int64"))
        self._o = _readonly(data["open"].to_numpy())
        self._h = _readonly(data["high"].to_numpy())
        self._l = _readonly(data["low"].to_numpy())
        self._c = _readonly(data["close"].to_numpy())
        self._v = _readonly(data["volume"].to_numpy())
        self._ind = {k: _readonly(v) for k, v in indicators.items()}
        self._i = -1

    # ---------- time ----------

    @property
    def bar_index(self) -> int:
        """Index of the current (just closed) bar, counting from the first bar loaded."""
        return self._i

    @property
    def ts(self) -> int:
        return int(self._ts[self._i])

    # ---------- history up to and including the current bar ----------

    @property
    def open(self) -> np.ndarray:
        return self._o[: self._i + 1]

    @property
    def high(self) -> np.ndarray:
        return self._h[: self._i + 1]

    @property
    def low(self) -> np.ndarray:
        return self._l[: self._i + 1]

    @property
    def close(self) -> np.ndarray:
        return self._c[: self._i + 1]

    @property
    def volume(self) -> np.ndarray:
        return self._v[: self._i + 1]

    def history(self, n: int | None = None) -> pd.DataFrame:
        """The last n bars (all if None) as a DataFrame, oldest first."""
        end = self._i + 1
        start = 0 if n is None else max(0, end - n)
        return pd.DataFrame(
            {
                "ts": self._ts[start:end],
                "open": self._o[start:end],
                "high": self._h[start:end],
                "low": self._l[start:end],
                "close": self._c[start:end],
                "volume": self._v[start:end],
            }
        )

    # ---------- indicators ----------

    def ind(self, name: str, lag: int = 0) -> float:
        """Indicator value at the current bar (lag=0) or `lag` bars earlier; NaN if
        not available yet."""
        j = self._i - lag
        if j < 0:
            return math.nan
        return float(self._ind[name][j])

    def ind_window(self, name: str, n: int) -> np.ndarray:
        """The last n values of an indicator, ending at the current bar."""
        end = self._i + 1
        return self._ind[name][max(0, end - n) : end]

    # ---------- account ----------

    @property
    def position(self) -> Position:
        return self._account.position

    @property
    def cash(self) -> float:
        """Wallet balance: capital + realised PnL - fees +/- funding."""
        return self._account.wallet

    @property
    def equity(self) -> float:
        """Wallet plus unrealised PnL at the current close."""
        return self._account.equity(float(self._c[self._i]))

    def open_orders(self) -> list[Order]:
        return self._account.open_orders()

    # ---------- helpers ----------

    def round_qty(self, qty: float) -> float:
        """Round a quantity down to the instrument's quantity step."""
        step = float(self.instrument.qty_step)
        if step <= 0:
            return qty
        n = math.floor(qty / step + 1e-9)
        decimals = max(0, -self.instrument.qty_step.as_tuple().exponent)  # type: ignore[operator]
        return round(n * step, decimals)

    def round_price(self, price: float) -> float:
        tick = float(self.instrument.tick_size)
        decimals = max(0, -self.instrument.tick_size.as_tuple().exponent)  # type: ignore[operator]
        return round(round(price / tick) * tick, decimals)

    def qty_for_notional(self, notional: float, price: float | None = None) -> float:
        """Quantity worth `notional` USDT at `price` (default: current close)."""
        p = float(self._c[self._i]) if price is None else price
        return self.round_qty(notional / p)

    def target_position(
        self,
        qty: float,
        *,
        stop_loss: float | None = None,
        take_profit: float | None = None,
        tag: str = "",
    ) -> list[Intent]:
        """Market order(s) that move the position to signed `qty` (0 = flat)."""
        qty = math.copysign(self.round_qty(abs(qty)), qty) if qty else 0.0
        delta = qty - self.position.qty
        step = float(self.instrument.qty_step)
        if abs(delta) < step / 2:
            return []
        flat_target = qty == 0
        return [
            OrderIntent(
                side="buy" if delta > 0 else "sell",
                qty=self.round_qty(abs(delta)),
                stop_loss=None if flat_target else stop_loss,
                take_profit=None if flat_target else take_profit,
                reduce_only=flat_target,
                tag=tag,
            )
        ]
