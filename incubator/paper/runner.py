"""Paper-trading runner: runs every active deployment (a strategy version in
stage `paper` assigned to one symbol) against an exchange adapter (the Bybit demo account, or SimExchange for dry runs).

Flow for each closed candle of a strategy's symbol and timeframe:
  1. sync fills from the exchange into the strategy's ledger;
  2. call strategy.on_bar with a Context over its recent history;
  3. pass each intent through the risk manager;
  4. record the order (status "submitting"), then send it with a deterministic
     orderLinkId; a lost response is resolved by looking the link id up,
     never by sending again;
  5. mark equity, check the daily-loss and drawdown limits.

Several deployments share one account; each has its own ledger and its own
symbol. One version may be deployed on several symbols, but a symbol has at most
one active deployment, because Bybit one-way positions and their stop-losses are
per symbol. Order link ids start with the deployment id, so two deployments of
the same version never mix up their orders. Everything is persisted in the
registry database, so a restart resumes where it stopped.

Safety: startup refuses read-only keys, keys that can withdraw, and anything
but the demo environment. The kill switch (DB flag) cancels every incubator
order and closes every incubator position, then stops the runner. It also
fires on repeated API errors, unresolved ledger mismatches and the
account-wide drawdown limit.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import math
import os
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, TypeVar

import numpy as np
import pandas as pd

from incubator.backtest.engine import compute_indicators
from incubator.core.alerts import Alerter
from incubator.core.config import AppConfig
from incubator.core.models import (
    Bar,
    CancelIntent,
    Fill,
    FillReason,
    Instrument,
    Intent,
    Order,
    OrderIntent,
    RunResult,
    StopsIntent,
    Trade,
)
from incubator.core.timeframes import Timeframe, floor_to_tf
from incubator.evaluation.metrics import compute_metrics
from incubator.paper.exchange import (
    DuplicateOrderError,
    ExchangeAdapter,
    ExchangeError,
    ExFill,
    ExOrder,
    OrderRequest,
)
from incubator.paper.ledger import Ledger
from incubator.paper.store import (
    OPEN_STATUSES,
    DeploymentInfo,
    PaperOrder,
    PaperStore,
    PaperStrategyState,
)
from incubator.registry.repo import Registry, VersionInfo
from incubator.risk import kill as killsw
from incubator.risk.manager import RiskManager
from incubator.sdk.context import Context
from incubator.sdk.discovery import get_strategy
from incubator.sdk.strategy import AnyStrategy

log = logging.getLogger(__name__)
T = TypeVar("T")
EPS = 1e-9


class StartupError(RuntimeError):
    pass


class KillSwitchError(RuntimeError):
    pass


def link_prefix(deployment_id: int) -> str:
    return f"i{deployment_id}-"


def kill_prefix(deployment_id: int) -> str:
    return f"k{deployment_id}-"


def utc_day(ms: int) -> str:
    return dt.datetime.fromtimestamp(ms / 1000, tz=dt.UTC).strftime("%Y-%m-%d")


@dataclass
class Slot:
    deployment: DeploymentInfo
    version: VersionInfo
    strategy: AnyStrategy
    instrument: Instrument
    tf: Timeframe
    state: PaperStrategyState
    ledger: Ledger
    risk: RiskManager
    history: pd.DataFrame
    eq_ts: list[int] = field(default_factory=list)
    eq: list[float] = field(default_factory=list)
    pos: list[float] = field(default_factory=list)
    trades: list[Trade] = field(default_factory=list)
    mismatches: int = 0

    @property
    def did(self) -> int:
        return self.deployment.id

    @property
    def symbol(self) -> str:
        return self.deployment.symbol

    @property
    def active(self) -> bool:
        return self.state.status == "running"

    def last_price(self) -> float:
        return float(self.history["close"].iloc[-1]) if len(self.history) else 0.0


class PaperRunner:
    def __init__(
        self,
        cfg: AppConfig,
        registry: Registry,
        exchange: ExchangeAdapter,
        alerter: Alerter,
        *,
        clock: Callable[[], float] = time.time,
        version_ids: list[int] | None = None,
    ) -> None:
        self.cfg = cfg
        self.registry = registry
        self.ex = exchange
        self.alerter = alerter
        self.store = PaperStore(registry)
        self.clock = clock
        self.version_ids = version_ids
        self.slots: dict[int, Slot] = {}
        self._api_errors = 0
        self._lock = asyncio.Lock()
        self._nudge = asyncio.Event()
        self._bars: asyncio.Queue[tuple[str, Timeframe, dict[str, float]]] = asyncio.Queue()
        self._stop_reason: str | None = None
        self.killed = False

    # ---------- helpers ----------

    def now_ms(self) -> int:
        return int(self.clock() * 1000)

    async def _ex(self, fn: Callable[..., T], *args: Any) -> T:
        """Call the exchange in a worker thread, counting consecutive failures."""
        try:
            out = await asyncio.to_thread(fn, *args)
        except ExchangeError:
            self._api_errors += 1
            if self._api_errors >= self.cfg.paper.max_api_errors and not self.killed:
                self.alerter.send(
                    "critical", "runner", f"{self._api_errors} consecutive API errors: kill switch"
                )
                killsw.request_kill(self.registry, "repeated API errors", "runner")
            raise
        self._api_errors = 0
        return out

    def _alert(self, level: str, msg: str, slot: Slot | None = None) -> None:
        src = f"#{slot.did} {slot.version.strategy} {slot.symbol}" if slot else "runner"
        self.alerter.send(level, src, msg, slot.version.id if slot else None)

    def _save(self, slot: Slot) -> None:
        slot.state.ledger = slot.ledger.to_state()
        self.store.save_strategy(slot.state)

    def _set_status(self, slot: Slot, status: str, reason: str) -> None:
        slot.state.status, slot.state.status_reason = status, reason
        self._save(slot)

    # ---------- startup ----------

    async def start(self) -> None:
        """Safety checks, then load strategies, history and state, then reconcile."""
        acct = await self._ex(self.ex.check_account)
        if acct.environment != "demo":
            raise StartupError(
                f"the exchange reports environment {acct.environment!r}; v1 runs on demo only"
            )
        if acct.read_only:
            raise StartupError(
                "the demo API key is read-only; create a Read-Write key (Orders + Positions)"
            )
        if acct.can_withdraw:
            raise StartupError("the API key has withdrawal permission; create a key without it")

        versions = {v.id: v for v in self.registry.list_versions(stage="paper")}
        if self.version_ids is not None:
            versions = {i: v for i, v in versions.items() if i in self.version_ids}
        deployments = [d for d in self.store.list_deployments() if d.version_id in versions]
        if not deployments:
            raise StartupError(
                "no active deployment of a version in stage paper; promote one, "
                "or add one with `incubator paper deploy`"
            )
        taken: dict[str, int] = {}
        for d in deployments:
            v = versions[d.version_id]
            try:
                slot = await self._load_slot(v, d, taken)
            except Exception as e:
                self.alerter.send(
                    "error", f"#{d.id} {v.strategy} {d.symbol}", f"not started: {e}", v.id
                )
                continue
            self.slots[d.id] = slot
            taken[d.symbol] = d.id
        if not self.slots:
            raise StartupError("no paper deployment could be started; see the alerts")
        await self.reconcile()
        names = ", ".join(
            f"#{s.did} {s.version.strategy} {s.symbol} {s.tf.value}" for s in self.slots.values()
        )
        self._alert("info", f"runner started on {self.ex.name}: {names}")

    async def _load_slot(self, v: VersionInfo, d: DeploymentInfo, taken: dict[str, int]) -> Slot:
        sym = d.symbol
        if sym in taken:  # the store allows one active deployment per symbol; belt and braces
            raise StartupError(f"{sym} is already traded by deployment #{taken[sym]}")
        cls = get_strategy(v.strategy)
        if cls.version != v.version or cls.source_hash() != v.source_hash:
            raise StartupError(
                "its code changed since it was registered; register and promote the new version"
            )
        strategy = cls(v.params)
        tf = Timeframe.parse(v.timeframe)
        inst = await self._ex(self.ex.get_instrument, sym)
        await self._ex(self.ex.set_leverage, sym, self.cfg.paper.leverage)

        state = self.store.load_strategy(d.id)
        if state is None:
            capital = self.cfg.paper.capital_per_strategy
            ledger = Ledger(
                symbol=sym, capital=capital, qty_step=float(inst.qty_step), bar_ms=tf.ms
            )
            run_id = f"paper-{uuid.uuid4().hex[:8]}"
            now = self.now_ms()
            self.registry.save_run(
                RunResult(
                    run_id=run_id,
                    kind="paper",
                    strategy=v.strategy,
                    version=v.version,
                    source_hash=v.source_hash,
                    params=v.params,
                    symbol=sym,
                    timeframe=tf,
                    start_ts=now,
                    end_ts=now,
                    config={
                        "exchange": self.ex.name,
                        "capital": capital,
                        "risk": self.cfg.risk.model_dump(),
                    },
                    trades=[],
                    fills=[],
                    rejected_orders=[],
                    equity_ts=[],
                    equity=[],
                    metrics={},
                ),
                v.id,
                purpose="paper",
                status="running",
            )
            state = PaperStrategyState(
                deployment_id=d.id,
                version_id=v.id,
                run_id=run_id,
                symbol=sym,
                timeframe=tf.value,
                status="running",
                capital=capital,
                ledger=ledger.to_state(),
                fill_cursor_ts=now,
                day=utc_day(now),
                day_start_equity=capital,
                peak_equity=capital,
            )
        else:
            run = self.registry.get_run(state.run_id)
            prev = (run.config.get("exchange") if run else None) or "?"
            if prev != self.ex.name:
                raise StartupError(
                    f"its paper state belongs to {prev!r}, not {self.ex.name!r}; "
                    f"run `incubator paper reset {d.id}` to start it fresh"
                )
            ledger = Ledger.from_state(state.ledger)
            if state.status in ("running", "stopped") and state.status_reason.startswith("runner"):
                state.status, state.status_reason = "running", ""
            self.registry.append_paper(state.run_id, status="running")
        history = await self._load_history(sym, tf, strategy)
        slot = Slot(
            d, v, strategy, inst, tf, state, ledger, RiskManager(self.cfg.risk, self.clock), history
        )
        ts, eq = self.registry.get_equity(state.run_id)
        slot.eq_ts, slot.eq, slot.pos = ts, eq, [0.0] * len(ts)
        slot.trades = self.registry.get_trades(state.run_id)
        self._save(slot)
        return slot

    async def _load_history(
        self, symbol: str, tf: Timeframe, strategy: AnyStrategy
    ) -> pd.DataFrame:
        n = max(self.cfg.paper.history_bars, strategy.warmup_bars + 10)
        end = floor_to_tf(self.now_ms(), tf) - tf.ms
        df = await self._ex(self.ex.get_candles, symbol, tf, end - n * tf.ms, end)
        return df.reset_index(drop=True)

    # ---------- bars ----------

    async def on_bar(self, symbol: str, tf: Timeframe, bar: dict[str, float]) -> None:
        async with self._lock:
            for slot in self.slots.values():
                if slot.symbol == symbol and slot.tf == tf:
                    await self._slot_bar(slot, bar)

    async def _slot_bar(self, slot: Slot, bar: dict[str, float]) -> None:
        ts = int(bar["ts"])
        if ts <= slot.state.last_bar_ts:
            return  # already handled (WS and REST can both deliver it)
        last_hist = int(slot.history["ts"].iloc[-1]) if len(slot.history) else 0
        if last_hist and ts > last_hist + slot.tf.ms:
            # missed bars (restart, dropped WS): fill history; decide on the newest bar only
            gap = await self._ex(
                self.ex.get_candles, slot.symbol, slot.tf, last_hist + slot.tf.ms, ts - slot.tf.ms
            )
            slot.history = pd.concat([slot.history, gap], ignore_index=True)
        if ts > last_hist:
            row = pd.DataFrame(
                [
                    {
                        k: bar.get(k, 0.0)
                        for k in ("ts", "open", "high", "low", "close", "volume", "turnover")
                    }
                ]
            )
            row["ts"] = row["ts"].astype("int64")
            slot.history = pd.concat([slot.history, row], ignore_index=True)
        slot.history = slot.history.drop_duplicates("ts", keep="last").sort_values("ts")
        slot.history = slot.history.iloc[
            -max(self.cfg.paper.history_bars, slot.strategy.warmup_bars + 10) :
        ].reset_index(drop=True)

        await self._sync_fills(slot)
        self._new_day(slot, ts)
        intents: list[Intent] = []
        if len(slot.history) > slot.strategy.warmup_bars:
            try:
                ctx = self._context(slot)
                b = Bar(
                    symbol=slot.symbol,
                    timeframe=slot.tf,
                    ts=ts,
                    open=bar["open"],
                    high=bar["high"],
                    low=bar["low"],
                    close=bar["close"],
                    volume=bar.get("volume", 0.0),
                )
                intents = list(slot.strategy.on_bar(b, ctx) or [])
            except Exception as e:
                self._set_status(slot, "error", f"strategy error: {type(e).__name__}: {e}")
                self._alert("error", f"strategy raised {type(e).__name__}: {e}; stopped", slot)
        slot.state.last_bar_ts = ts
        slot.state.last_signals = [
            {"ts": ts, "intent": type(i).__name__, **i.model_dump(exclude_none=True)}
            for i in intents
        ]
        if intents and slot.active:
            await self._execute(slot, intents, ts, bar["close"])
        self._mark(slot, ts + slot.tf.ms, bar["close"])
        await self._check_limits(slot)
        self._save(slot)

    def _context(self, slot: Slot) -> Context:
        data = slot.history
        ind = compute_indicators(slot.strategy, data)
        ctx = Context(
            symbol=slot.symbol,
            timeframe=slot.tf,
            data=data,
            indicators=ind,
            instrument=slot.instrument,
            account=slot.ledger,
        )
        ctx._i = len(data) - 1
        return ctx

    # ---------- orders ----------

    def _round_qty(self, slot: Slot, q: float) -> float:
        step = float(slot.instrument.qty_step)
        return math.floor(q / step + 1e-9) * step

    async def _execute(self, slot: Slot, intents: list[Intent], bar_ts: int, price: float) -> None:
        for n, it in enumerate(intents):
            if isinstance(it, CancelIntent):
                await self._cancel(slot, it.order_id)
            elif isinstance(it, StopsIntent):
                why = slot.risk.check_stops(it, slot.ledger, price)
                if why:
                    self._alert("warning", f"stops change rejected: {why}", slot)
                    continue
                try:
                    await self._ex(self.ex.set_stops, slot.symbol, it.stop_loss, it.take_profit)
                    slot.ledger.stop_loss, slot.ledger.take_profit = it.stop_loss, it.take_profit
                except ExchangeError as e:
                    self._alert("warning", f"setting stops failed: {e}", slot)
            elif isinstance(it, OrderIntent):
                await self._place(slot, it, f"{link_prefix(slot.did)}{bar_ts // 1000}-{n}", price)

    async def _place(self, slot: Slot, it: OrderIntent, link_id: str, price: float) -> None:
        qty = self._round_qty(slot, it.qty)
        if it.reduce_only and slot.ledger.qty:
            qty = min(qty, abs(slot.ledger.qty))
        inst = slot.instrument
        po = PaperOrder(
            link_id=link_id,
            deployment_id=slot.did,
            symbol=slot.symbol,
            side=it.side,
            type=it.type,
            qty=qty,
            price=it.price,
            stop_loss=it.stop_loss,
            take_profit=it.take_profit,
            reduce_only=it.reduce_only,
            tag=it.tag,
            status="submitting",
        )
        if self.store.get_order(link_id) is not None:
            return  # this decision was already sent (restart replaying the same bar)
        why = None
        if qty <= 0 or qty < float(inst.min_order_qty) - EPS:
            why = f"qty {qty} below minimum {inst.min_order_qty}"
        elif not it.reduce_only and qty * (it.price or price) < float(inst.min_notional) - EPS:
            why = f"notional below minimum {inst.min_notional}"
        else:
            why = slot.risk.check_order(it.model_copy(update={"qty": qty}), slot.ledger, price)
        if why:
            po.status, po.reason = "rejected", f"risk: {why}"
            self.store.save_order(po)
            self._alert("warning", f"order rejected by risk manager: {why}", slot)
            return
        self.store.save_order(po)  # write-ahead: recorded before it is sent
        slot.risk.record_order()
        req = OrderRequest(
            link_id=link_id,
            symbol=slot.symbol,
            side=it.side,
            type=it.type,
            qty=qty,
            price=it.price,
            stop_loss=it.stop_loss,
            take_profit=it.take_profit,
            reduce_only=it.reduce_only,
        )
        ex: ExOrder | None
        try:
            ex = await self._ex(self.ex.place_order, req)
        except DuplicateOrderError:
            ex = await self._lookup(slot, po)
        except ExchangeError as e:
            if e.transient:
                ex = await self._lookup(slot, po)  # did it land? never resend
            else:
                po.status, po.reason = "rejected", str(e)
                self.store.save_order(po)
                self._alert("warning", f"order rejected by the exchange: {e}", slot)
                return
        if ex is None:
            return
        self._record_order(slot, po, ex)
        if not it.reduce_only and slot.ledger.qty * (1 if it.side == "buy" else -1) >= 0:
            if it.stop_loss is not None:
                slot.ledger.stop_loss = it.stop_loss
            if it.take_profit is not None:
                slot.ledger.take_profit = it.take_profit
        if it.type == "market":
            await self._sync_fills(slot)

    async def _lookup(self, slot: Slot, po: PaperOrder) -> ExOrder | None:
        try:
            ex = await self._ex(self.ex.get_order, po.symbol, po.link_id)
        except ExchangeError:
            return None  # stays "submitting"; resolved by the next reconcile
        if ex is None:
            po.status, po.reason = "failed", "never reached the exchange; not resent"
            self.store.save_order(po)
            self._alert(
                "warning", f"order {po.link_id} did not reach the exchange; not resent", slot
            )
        return ex

    def _record_order(self, slot: Slot, po: PaperOrder, ex: ExOrder) -> None:
        po.exchange_id = ex.exchange_id or po.exchange_id
        po.status, po.filled_qty, po.avg_price = ex.status, ex.filled_qty, ex.avg_price
        po.reason = ex.reason or po.reason
        self.store.save_order(po)
        slot.ledger.orders = [o for o in slot.ledger.orders if o.id != po.link_id]
        if ex.status == "open":
            slot.ledger.orders.append(
                Order(
                    id=po.link_id,
                    symbol=po.symbol,
                    side=po.side,
                    type=po.type,
                    qty=po.qty,
                    price=po.price,
                    stop_loss=po.stop_loss,
                    take_profit=po.take_profit,
                    reduce_only=po.reduce_only,
                    tag=po.tag,
                    created_ts=self.now_ms(),
                )
            )

    async def _cancel(self, slot: Slot, order_id: str | None) -> None:
        for o in list(slot.ledger.orders):
            if order_id is None or o.id == order_id:
                try:
                    await self._ex(self.ex.cancel_order, slot.symbol, o.id)
                    ex = await self._ex(self.ex.get_order, slot.symbol, o.id)
                except ExchangeError as e:
                    self._alert("warning", f"cancel {o.id} failed: {e}", slot)
                    continue
                po = self.store.get_order(o.id)
                if po and ex:
                    self._record_order(slot, po, ex)

    # ---------- fills ----------

    def _owns(self, slot: Slot, f: ExFill) -> bool:
        if f.link_id.startswith((link_prefix(slot.did), kill_prefix(slot.did))):
            return True
        # exchange-created closes (stop-loss, take-profit, liquidation) and funding on our symbol
        return f.link_id == "" and (
            bool(f.stop_type) or f.exec_type in ("BustTrade", "Funding", "AdlTrade")
        )

    @staticmethod
    def _reason(f: ExFill) -> FillReason:
        st = f.stop_type.lower()
        if "stoploss" in st or "stop_loss" in st or st == "stop":
            return "stop_loss"
        if "takeprofit" in st:
            return "take_profit"
        if f.exec_type in ("BustTrade", "AdlTrade"):
            return "liquidation"
        if f.link_id.startswith("k"):
            return "end"
        return "order"

    async def sync_fills(self) -> None:
        async with self._lock:
            for slot in self.slots.values():
                await self._sync_fills(slot)

    async def _sync_fills(self, slot: Slot) -> None:
        try:
            fills = await self._ex(
                self.ex.get_fills, slot.symbol, max(0, slot.state.fill_cursor_ts - 60_000)
            )
        except ExchangeError as e:
            log.warning("fill sync failed", extra={"version": slot.did, "error": str(e)})
            return
        touched: set[str] = set()
        for f in fills:
            if self.store.has_fill(f.exec_id):
                continue
            ours = self._owns(slot, f)
            reason = self._reason(f)
            closed: list[Trade] = []
            slot.state.fill_cursor_ts = max(slot.state.fill_cursor_ts, f.ts)
            if ours and f.exec_type == "Funding":
                slot.ledger.apply_funding(f.fee)
            elif ours:
                closed = slot.ledger.apply_fill(f.side, f.qty, f.price, f.fee, f.ts, reason)
            # the fill, the ledger it produced and the trades it closed commit together
            slot.state.ledger = slot.ledger.to_state()
            self.store.book_fill(
                {
                    "exec_id": f.exec_id,
                    "deployment_id": slot.did if ours else -1,
                    "link_id": f.link_id,
                    "symbol": f.symbol,
                    "side": f.side,
                    "qty": f.qty,
                    "price": f.price,
                    "fee": f.fee,
                    "exec_type": f.exec_type,
                    "reason": reason,
                    "ts": f.ts,
                },
                slot.state,
                closed,
            )
            if not ours:
                self._alert(
                    "warning",
                    f"execution {f.exec_id} on {f.symbol} is not from the incubator",
                    slot,
                )
                continue
            if f.exec_type == "Funding":
                continue
            if f.link_id:
                touched.add(f.link_id)
            if closed:
                slot.trades.extend(closed)
            fill = Fill(
                order_id=f.link_id or None,
                ts=f.ts,
                symbol=f.symbol,
                side=f.side,
                qty=f.qty,
                price=f.price,
                fee=f.fee,
                liquidity="taker",
                reason=reason,
            )
            try:
                if len(slot.history) > slot.strategy.warmup_bars:
                    slot.strategy.on_fill(fill, self._context(slot))
            except Exception as e:
                self._alert("error", f"on_fill raised {type(e).__name__}: {e}", slot)
            if self.cfg.alerts.fills:
                pnl = f"  trade net {closed[0].net_pnl:+.2f}" if closed else ""
                self._alert(
                    "info", f"{reason} {f.side} {f.qty:g} {f.symbol} @ {f.price:g}{pnl}", slot
                )
        for link in touched:
            po = self.store.get_order(link)
            if po and po.status in OPEN_STATUSES:
                try:
                    ex = await self._ex(self.ex.get_order, slot.symbol, link)
                except ExchangeError:
                    continue
                if ex:
                    self._record_order(slot, po, ex)
        if fills:
            self._save(slot)

    # ---------- equity and limits ----------

    def _mark(self, slot: Slot, ts: int, price: float) -> None:
        eq = slot.ledger.equity(price)
        slot.eq_ts.append(ts)
        slot.eq.append(eq)
        slot.pos.append(slot.ledger.qty)
        slot.state.peak_equity = max(slot.state.peak_equity, eq)
        metrics: dict[str, Any] = {}
        if len(slot.eq) >= 2:
            metrics = compute_metrics(
                ts=np.asarray(slot.eq_ts),
                equity=np.asarray(slot.eq),
                position=np.asarray(slot.pos),
                trades=slot.trades,
                timeframe=slot.tf,
                initial_capital=slot.state.capital,
                benchmark_start=float(slot.history["close"].iloc[0]),
                benchmark_end=price,
            )
        self.registry.append_paper(slot.state.run_id, equity=[(ts, eq)], metrics=metrics, end_ts=ts)

    def _new_day(self, slot: Slot, ts: int) -> None:
        day = utc_day(ts + slot.tf.ms)
        if day == slot.state.day:
            return
        eq = slot.ledger.equity(slot.last_price())
        if self.cfg.alerts.daily_summary and slot.state.day:
            pnl = eq - slot.state.day_start_equity
            self._alert(
                "info",
                f"daily summary {slot.state.day}: equity {eq:.2f} ({pnl:+.2f}), "
                f"position {slot.ledger.qty:g}, trades so far {len(slot.trades)}",
                slot,
            )
        slot.state.day, slot.state.day_start_equity = day, eq
        if slot.state.status == "paused" and slot.state.status_reason.startswith("daily loss"):
            self._set_status(slot, "running", "")
            self._alert("info", "new UTC day: resumed after the daily loss pause", slot)

    async def _check_limits(self, slot: Slot) -> None:
        if slot.state.status not in ("running",):
            return
        eq = slot.ledger.equity(slot.last_price())
        breach = slot.risk.check_limits(eq, slot.state.day_start_equity, slot.state.peak_equity)
        if breach is None:
            return
        if breach.action == "pause":
            await self._cancel(slot, None)
            self._set_status(slot, "paused", breach.reason)
            self._alert("warning", f"paused: {breach.reason}", slot)
        else:
            await self._retire(slot.version.id, breach.reason)
        # account-wide drawdown across all paper strategies
        total = sum(s.ledger.equity(s.last_price()) for s in self.slots.values())
        peak = sum(s.state.peak_equity for s in self.slots.values())
        if peak > 0 and total <= peak * (1 - self.cfg.risk.account_max_drawdown):
            self._alert("critical", f"account drawdown {1 - total / peak:.1%}: kill switch")
            killsw.request_kill(self.registry, "account-wide drawdown limit", "runner")

    async def _retire(self, version_id: int, reason: str) -> None:
        """A version breached its drawdown limit on one symbol: close it on every
        symbol it trades, deactivate its deployments and retire it."""
        for s in [s for s in self.slots.values() if s.version.id == version_id]:
            if s.state.status != "stopped":
                await self._flatten(s, "drawdown limit")
            self._set_status(s, "stopped", reason)
            self.store.deactivate_deployment(s.did, f"retired: {reason}")
            self.registry.append_paper(s.state.run_id, status="retired")
            self._alert("critical", f"retired: {reason}; position closed", s)
        self.registry.set_stage(version_id, "retired", f"automatic: {reason}")

    # ---------- reconciliation ----------

    async def reconcile(self) -> None:
        async with self._lock:
            for slot in self.slots.values():
                try:
                    await self._reconcile(slot)
                except ExchangeError as e:
                    log.warning("reconcile failed", extra={"version": slot.did, "error": str(e)})

    async def _reconcile(self, slot: Slot) -> None:
        # 1. orders whose fate is unknown or still open
        for po in self.store.orders(slot.did, statuses=OPEN_STATUSES):
            ex = await self._ex(self.ex.get_order, po.symbol, po.link_id)
            if ex is None:
                if po.status == "submitting":
                    po.status, po.reason = "failed", "never reached the exchange; not resent"
                    self.store.save_order(po)
                else:
                    po.status = "cancelled"
                    self.store.save_order(po)
                slot.ledger.orders = [o for o in slot.ledger.orders if o.id != po.link_id]
            else:
                self._record_order(slot, po, ex)
        # 2. executions while we were away
        await self._sync_fills(slot)
        # 3. position check
        (pos,) = await self._ex(self.ex.get_positions, [slot.symbol])
        step = float(slot.instrument.qty_step)
        if abs(pos.qty - slot.ledger.qty) > step / 2:
            slot.mismatches += 1
            msg = f"ledger mismatch on {slot.symbol}: exchange {pos.qty:g}, ledger {slot.ledger.qty:g}"
            if slot.state.status != "stopped" or not slot.state.status_reason.startswith(
                "ledger mismatch"
            ):
                await self._cancel(slot, None)
                self._set_status(slot, "stopped", msg)
                self._alert("critical", f"{msg}; strategy stopped", slot)
            elif slot.mismatches >= 2:
                self._alert("critical", f"{msg} is still unresolved: kill switch", slot)
                killsw.request_kill(self.registry, "unresolved ledger mismatch", "runner")
            return
        slot.mismatches = 0
        if slot.state.status == "stopped" and slot.state.status_reason.startswith(
            "ledger mismatch"
        ):
            self._set_status(slot, "running", "")
            self._alert("info", "ledger matches the exchange again; resumed", slot)
        # 4. every position carries a stop-loss (exchange side is the truth)
        if pos.qty != 0:
            if pos.stop_loss is not None:
                slot.ledger.stop_loss, slot.ledger.take_profit = pos.stop_loss, pos.take_profit
            elif self.cfg.risk.require_stop_loss:
                if slot.ledger.stop_loss is not None:
                    await self._ex(
                        self.ex.set_stops,
                        slot.symbol,
                        slot.ledger.stop_loss,
                        slot.ledger.take_profit,
                    )
                    self._alert(
                        "warning", "position had no stop-loss on the exchange; restored it", slot
                    )
                else:
                    await self._flatten(slot, "no stop-loss")
                    self._alert("critical", "position without a stop-loss: closed", slot)
        self._save(slot)

    # ---------- flatten / kill ----------

    async def _flatten(self, slot: Slot, why: str) -> None:
        """Cancel the strategy's open orders and close its position on the exchange."""
        for po in self.store.orders(slot.did, statuses=OPEN_STATUSES):
            await self._ex(self.ex.cancel_order, slot.symbol, po.link_id)
            po.status, po.reason = "cancelled", why
            self.store.save_order(po)
        for o in await self._ex(self.ex.open_orders, slot.symbol):
            if o.link_id.startswith(link_prefix(slot.did)):
                await self._ex(self.ex.cancel_order, slot.symbol, o.link_id)
        slot.ledger.orders = []
        (pos,) = await self._ex(self.ex.get_positions, [slot.symbol])
        if abs(pos.qty) > EPS:
            link = f"{kill_prefix(slot.did)}{self.now_ms()}"
            req = OrderRequest(
                link_id=link,
                symbol=slot.symbol,
                side="sell" if pos.qty > 0 else "buy",
                type="market",
                qty=abs(pos.qty),
                reduce_only=True,
            )
            self.store.save_order(
                PaperOrder(
                    link_id=link,
                    deployment_id=slot.did,
                    symbol=slot.symbol,
                    side=req.side,
                    type="market",
                    qty=req.qty,
                    reduce_only=True,
                    tag=why,
                    status="submitting",
                )
            )
            got: ExOrder | None
            try:
                got = await self._ex(self.ex.place_order, req)
            except ExchangeError as e:
                if not e.transient and not isinstance(e, DuplicateOrderError):
                    raise
                got = await self._ex(self.ex.get_order, slot.symbol, link)
            kpo = self.store.get_order(link)
            if kpo and got:
                self._record_order(slot, kpo, got)
        await self._sync_fills(slot)

    async def kill(self, reason: str) -> dict[str, Any]:
        """Cancel every incubator order and close every incubator position, then stop."""
        self.killed = True
        t0 = time.perf_counter()
        problems: list[str] = []
        async with self._lock:
            for slot in self.slots.values():
                for attempt in range(3):
                    try:
                        await self._flatten(slot, f"kill switch: {reason}")
                        (pos,) = await self._ex(self.ex.get_positions, [slot.symbol])
                        if abs(pos.qty) > EPS:
                            raise KillSwitchError(f"{slot.symbol} still has {pos.qty:g}")
                        break
                    except (ExchangeError, KillSwitchError) as e:
                        if attempt == 2:
                            problems.append(f"#{slot.did} {slot.symbol}: {e}")
                        await asyncio.sleep(0.5)
                self._set_status(slot, "stopped", f"kill switch: {reason}")
                self.registry.append_paper(slot.state.run_id, status="stopped")
        secs = time.perf_counter() - t0
        ok = not problems
        result = {
            "ts": self.now_ms(),
            "ok": ok,
            "seconds": round(secs, 2),
            "detail": "; ".join(problems) or "all orders cancelled, all positions closed",
        }
        self.registry.set_flag(killsw.KILL_DONE, json.dumps(result))
        self.registry.clear_flag(killsw.KILL)
        self._alert("critical", f"kill switch ({reason}): {result['detail']} in {secs:.1f} s")
        self._stop_reason = f"kill switch: {reason}"
        return result

    # ---------- control and main loop ----------

    def heartbeat(self) -> None:
        self.registry.set_flag(
            killsw.HEARTBEAT,
            json.dumps(
                {
                    "pid": os.getpid(),
                    "ts": self.now_ms(),
                    "exchange": self.ex.name,
                    "strategies": sorted(self.slots),
                }
            ),
        )

    async def check_control(self) -> None:
        k = killsw.kill_requested(self.registry)
        if k and not self.killed:
            await self.kill(str(k.get("reason", "requested")))
            return
        if self.registry.get_flag(killsw.STOP):
            self.registry.clear_flag(killsw.STOP)
            self._stop_reason = "stop requested"

    def _bar_from_thread(
        self, loop: asyncio.AbstractEventLoop
    ) -> Callable[[str, Timeframe, dict[str, float]], None]:
        def cb(symbol: str, tf: Timeframe, bar: dict[str, float]) -> None:
            loop.call_soon_threadsafe(self._bars.put_nowait, (symbol, tf, bar))

        return cb

    def _nudge_from_thread(self, loop: asyncio.AbstractEventLoop) -> Callable[[str], None]:
        def cb(_topic: str) -> None:
            loop.call_soon_threadsafe(self._nudge.set)

        return cb

    async def _bar_loop(self) -> None:
        while True:
            symbol, tf, bar = await self._bars.get()
            try:
                await self.on_bar(symbol, tf, bar)
            except ExchangeError as e:
                log.warning("bar handling failed", extra={"error": str(e)})

    async def _rest_bar_loop(self) -> None:
        """Fallback when the WebSocket misses a candle: fetch it over REST."""
        while True:
            await asyncio.sleep(5)
            for key in {(s.symbol, s.tf) for s in self.slots.values()}:
                symbol, tf = key
                expected = floor_to_tf(self.now_ms(), tf) - tf.ms
                lagging = [
                    s
                    for s in self.slots.values()
                    if (s.symbol, s.tf) == key and s.state.last_bar_ts < expected
                ]
                if (
                    not lagging
                    or self.now_ms() < expected + tf.ms + self.cfg.paper.bar_grace_seconds * 1000
                ):
                    continue
                try:
                    df = await self._ex(self.ex.get_candles, symbol, tf, expected, expected)
                except ExchangeError:
                    continue
                if len(df):
                    await self.on_bar(
                        symbol, tf, {str(k): float(v) for k, v in df.iloc[-1].to_dict().items()}
                    )

    async def _fill_loop(self) -> None:
        while True:
            try:
                await asyncio.wait_for(self._nudge.wait(), timeout=self.cfg.paper.fill_poll_seconds)
                await asyncio.sleep(0.3)  # let a burst of executions arrive
            except TimeoutError:
                pass
            self._nudge.clear()
            await self.sync_fills()

    async def _reconcile_loop(self) -> None:
        while True:
            await asyncio.sleep(self.cfg.paper.reconcile_seconds)
            await self.reconcile()

    def request_stop(self, reason: str = "stop requested") -> None:
        """Ask the main loop to stop gracefully (used by the SIGTERM handler)."""
        self._stop_reason = self._stop_reason or reason

    async def run(self) -> str:
        """Start, then trade until stopped or killed. Returns why it stopped."""
        await self.start()
        loop = asyncio.get_running_loop()
        keys = sorted(
            {(s.symbol, s.tf) for s in self.slots.values()}, key=lambda k: (k[0], k[1].ms)
        )
        self.ex.stream(list(keys), self._bar_from_thread(loop), self._nudge_from_thread(loop))
        tasks = [
            asyncio.create_task(c())
            for c in (self._bar_loop, self._rest_bar_loop, self._fill_loop, self._reconcile_loop)
        ]
        last_hb = 0.0
        try:
            while self._stop_reason is None:
                if time.monotonic() - last_hb >= 2:
                    self.heartbeat()
                    last_hb = time.monotonic()
                await self.check_control()
                for t in tasks:
                    if t.done() and t.exception():
                        raise t.exception()  # type: ignore[misc]
                await asyncio.sleep(self.cfg.paper.control_poll_seconds)
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.ex.close()
            for slot in self.slots.values():
                if slot.state.status == "running":
                    slot.state.status_reason = "runner stopped"
                self._save(slot)
                if not self.killed:
                    self.registry.append_paper(slot.state.run_id, status="stopped")
            self.registry.clear_flag(killsw.HEARTBEAT)
        self._alert("info", f"runner stopped: {self._stop_reason}")
        return self._stop_reason or "stopped"


async def offline_kill(
    registry: Registry, exchange: ExchangeAdapter, reason: str
) -> dict[str, Any]:
    """Kill switch when no runner is running: cancel every incubator order and close
    every position on the symbols paper deployments trade. Ledgers catch up from the
    exchange executions the next time the runner starts.

    Several states can share a symbol (an undeployed deployment's old state and the
    active one). The exchange holds one position per symbol, so it is closed once,
    under the kill id of its owner: the active deployment, else the newest state."""
    store = PaperStore(registry)
    t0 = time.perf_counter()
    problems: list[str] = []
    states = store.list_strategies()
    active = {d.id for d in store.list_deployments()}
    by_symbol: dict[str, list[PaperStrategyState]] = {}
    for st in states:
        by_symbol.setdefault(st.symbol, []).append(st)
    for sym, group in by_symbol.items():
        owners = [st for st in group if st.deployment_id in active] or group
        owner = max(owners, key=lambda st: st.deployment_id)
        try:
            prefixes = tuple(
                p
                for st in group
                for p in (link_prefix(st.deployment_id), kill_prefix(st.deployment_id))
            )
            for o in await asyncio.to_thread(exchange.open_orders, sym):
                if o.link_id.startswith(prefixes):
                    await asyncio.to_thread(exchange.cancel_order, sym, o.link_id)
            for st in group:
                for po in store.orders(st.deployment_id, statuses=OPEN_STATUSES):
                    po.status, po.reason = "cancelled", f"kill switch: {reason}"
                    store.save_order(po)
            (pos,) = await asyncio.to_thread(exchange.get_positions, [sym])
            if abs(pos.qty) > EPS:
                link = f"{kill_prefix(owner.deployment_id)}{int(time.time() * 1000)}"
                req = OrderRequest(
                    link_id=link,
                    symbol=sym,
                    side="sell" if pos.qty > 0 else "buy",
                    type="market",
                    qty=abs(pos.qty),
                    reduce_only=True,
                )
                store.save_order(
                    PaperOrder(
                        link_id=link,
                        deployment_id=owner.deployment_id,
                        symbol=sym,
                        side=req.side,
                        type="market",
                        qty=req.qty,
                        reduce_only=True,
                        tag="kill switch",
                        status="submitting",
                    )
                )
                ex = await asyncio.to_thread(exchange.place_order, req)
                kpo = store.get_order(link)
                if kpo:
                    kpo.status, kpo.exchange_id = ex.status, ex.exchange_id
                    store.save_order(kpo)
                (pos,) = await asyncio.to_thread(exchange.get_positions, [sym])
                if abs(pos.qty) > EPS:
                    problems.append(f"{sym} still has {pos.qty:g}")
            for st in group:
                st.status, st.status_reason = "stopped", f"kill switch: {reason}"
                store.save_strategy(st)
        except ExchangeError as e:
            problems.append(f"#{owner.deployment_id} {sym}: {e}")
    secs = time.perf_counter() - t0
    result = {
        "ts": int(time.time() * 1000),
        "ok": not problems,
        "seconds": round(secs, 2),
        "detail": "; ".join(problems) or f"{len(by_symbol)} symbols flattened",
    }
    registry.set_flag(killsw.KILL_DONE, json.dumps(result))
    registry.clear_flag(killsw.KILL)
    return result
