"""Kill switch and runner control flags, shared through the registry database.

`incubator kill` and the dashboard button set the kill flag; the paper runner
checks it every `paper.control_poll_seconds`, cancels every open incubator
order, closes every incubator position, then stops. The runner also sets it
itself on repeated API errors, unresolved ledger mismatches, or the
account-wide drawdown limit.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable

from incubator.registry.repo import Registry

KILL = "kill"  # value: JSON {"reason", "source", "ts"}
KILL_DONE = "kill_done"  # value: JSON {"ts", "ok", "detail"}
STOP = "stop"  # graceful stop: no flattening, exchange-side stops stay
HEARTBEAT = "runner_heartbeat"  # value: JSON {"pid", "ts", "strategies"}


def request_kill(registry: Registry, reason: str, source: str) -> int:
    ts = int(time.time() * 1000)
    registry.clear_flag(KILL_DONE)
    registry.set_flag(KILL, json.dumps({"reason": reason, "source": source, "ts": ts}))
    return ts


def kill_requested(registry: Registry) -> dict[str, object] | None:
    f = registry.get_flag(KILL)
    return json.loads(f[0]) if f else None


def runner_alive(registry: Registry, max_age_s: float = 10.0) -> dict[str, object] | None:
    f = registry.get_flag(HEARTBEAT)
    if not f:
        return None
    hb: dict[str, object] = json.loads(f[0])
    age = time.time() * 1000 - f[1]
    return hb if age <= max_age_s * 1000 else None


def runner_still_beating(
    registry: Registry, wait_s: float = 5.0, sleep: Callable[[float], None] = time.sleep
) -> bool:
    """True when another runner is really alive: its heartbeat is fresh AND still
    advancing. A runner that crashed leaves a fresh-looking heartbeat behind for a
    few seconds; a live one rewrites it every 2 s, so waiting `wait_s` tells them apart."""
    if not runner_alive(registry):
        return False
    f = registry.get_flag(HEARTBEAT)
    first = f[1] if f else 0
    sleep(wait_s)
    f = registry.get_flag(HEARTBEAT)
    return f is not None and f[1] != first and runner_alive(registry) is not None
