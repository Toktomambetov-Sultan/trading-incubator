"""Helpers shared by the short-term strategies (not a strategy module: starts with _)."""

from __future__ import annotations

HOUR_MS = 3_600_000


def time_stop_hit(bar_ts: int, bar_ms: int, entry_ts: int, max_hold_hours: float) -> bool:
    """True when the position, opened at entry_ts, has been held max_hold_hours by the
    close of the bar opening at bar_ts. An exit decided now fills at the next open,
    which is exactly the limit."""
    return entry_ts > 0 and bar_ts + bar_ms - entry_ts >= max_hold_hours * HOUR_MS


def trail(stop: float | None, close: float, atr: float, k: float, long: bool) -> float | None:
    """A trailing stop k ATRs from close that only ever tightens; k <= 0 leaves it alone."""
    if k <= 0:
        return stop
    cand = close - k * atr if long else close + k * atr
    if stop is None:
        return cand
    return max(stop, cand) if long else min(stop, cand)
