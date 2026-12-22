"""The Strategy base class. A strategy is one class in incubator/strategies/<name>.py.

Strategies do no I/O: they receive bars and return intents. They never call
the exchange, read files or use the clock, so the same code runs unchanged in
the backtester and the paper runner.
"""

from __future__ import annotations

import hashlib
import inspect
from abc import ABC, abstractmethod
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, cast

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from incubator.core.models import Bar, Fill, Intent

if TYPE_CHECKING:
    from incubator.sdk.context import Context


class Params(BaseModel):
    """Base for strategy parameters. Unknown keys are rejected."""

    model_config = ConfigDict(extra="forbid", frozen=True)


def param(
    default: Any, *, low: float, high: float, step: float | None = None, description: str = ""
) -> Any:
    """A tunable parameter: validated to [low, high]; sweeps search that range."""
    sweep: dict[str, Any] = {"low": low, "high": high}
    if step is not None:
        sweep["step"] = step
    return Field(
        default, ge=low, le=high, description=description, json_schema_extra={"sweep": sweep}
    )


IndicatorValues = pd.Series | np.ndarray


class Strategy[P: Params](ABC):
    """Subclass this, set the class attributes, and implement on_bar.

    Class attributes:
        name          unique id, e.g. "ma_cross" (used on the CLI)
        version       bump when the logic changes; the source hash also tracks edits
        params_model  the Params subclass with defaults and sweep ranges
        symbols       default universe, e.g. ["BTCUSDT", "ETHUSDT"]
        timeframe     default timeframe, e.g. "1h"
    """

    name: ClassVar[str]
    version: ClassVar[str] = "1"
    params_model: ClassVar[type[Params]] = Params
    symbols: ClassVar[tuple[str, ...]] = ("BTCUSDT",)
    timeframe: ClassVar[str] = "1h"

    def __init__(self, params: Params | Mapping[str, Any] | None = None) -> None:
        if isinstance(params, BaseModel):
            params = params.model_dump()
        self.params: P = cast(P, self.params_model.model_validate(dict(params or {})))

    @property
    def warmup_bars(self) -> int:
        """Bars of history needed before on_bar is first called."""
        return 0

    def indicators(self, data: pd.DataFrame) -> Mapping[str, IndicatorValues]:
        """Indicator series from OHLCV history (columns ts, open, high, low, close,
        volume, turnover). Must be causal: the value at bar t may use only bars
        <= t. The engine checks this on every run and refuses look-ahead."""
        return {}

    def on_start(self, ctx: Context) -> None:
        """Called once before the first bar."""

    @abstractmethod
    def on_bar(self, bar: Bar, ctx: Context) -> list[Intent]:
        """Called when a bar closes. Return the intents to act on at the next bar."""

    def on_fill(self, fill: Fill, ctx: Context) -> None:
        """Called for each fill, before on_bar of the bar it happened in."""

    # ---------- identity ----------

    @classmethod
    def source_file(cls) -> Path:
        return Path(inspect.getfile(cls))

    @classmethod
    def source_hash(cls) -> str:
        """First 12 hex chars of the SHA-256 of the strategy's source file
        ("unknown" for a class defined without one, e.g. in a REPL)."""
        try:
            data = cls.source_file().read_bytes()
        except (TypeError, OSError):
            return "unknown"
        return hashlib.sha256(data).hexdigest()[:12]

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "source_hash": self.source_hash(),
            "params": self.params.model_dump(),
        }


AnyStrategy = Strategy[Any]
