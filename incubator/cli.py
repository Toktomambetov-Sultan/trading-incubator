"""Command-line interface: `incubator <group> <command>`."""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any

import typer

from incubator.backtest.config import BacktestConfig
from incubator.backtest.engine import LookAheadError, run_backtest
from incubator.core.config import AppConfig, load_config
from incubator.core.logging import setup_logging
from incubator.core.models import DatasetKey
from incubator.core.timeframes import Timeframe
from incubator.data import downloader
from incubator.data.bybit_client import BybitMarketClient, RateLimitBanError
from incubator.data.downloader import MarketDataClient
from incubator.data.store import MarketStore
from incubator.evaluation.market import MissingDataError
from incubator.evaluation.service import Evaluator
from incubator.evaluation.sweep import StrategyClass, best_point
from incubator.registry.repo import GateResult, Registry, VersionInfo
from incubator.sdk.discovery import discover_strategies, get_strategy

app = typer.Typer(no_args_is_help=True, help="Trading algorithm incubator.")
data_app = typer.Typer(no_args_is_help=True, help="Download and inspect market data.")
app.add_typer(data_app, name="data")

log = logging.getLogger("incubator.cli")

ConfigOpt = Annotated[
    Path | None, typer.Option("--config", "-c", help="YAML config (default: config/default.yaml)")
]


def _make_client(cfg: AppConfig) -> MarketDataClient:
    return BybitMarketClient(
        request_interval=cfg.bybit.request_interval,
        timeout=cfg.bybit.timeout,
        max_retries=cfg.bybit.max_retries,
    )


# Tests replace this to run the CLI against a fake market.
client_factory = _make_client


def _setup(config: Path | None) -> AppConfig:
    cfg = load_config(config)
    setup_logging("cli", cfg.logging.dir, cfg.logging.level)
    return cfg


def _fmt_ts(ms: int) -> str:
    return dt.datetime.fromtimestamp(ms / 1000, tz=dt.UTC).strftime("%Y-%m-%d %H:%M")


@data_app.command("fetch")
def data_fetch(
    symbol: Annotated[
        list[str] | None,
        typer.Option("--symbol", "-s", help="Symbol(s); repeat the option. Default: config."),
    ] = None,
    tf: Annotated[
        list[str] | None,
        typer.Option("--tf", "-t", help="Timeframe(s), e.g. 1h, 15m. Default: config."),
    ] = None,
    since: Annotated[
        str | None, typer.Option(help="First date (UTC, YYYY-MM-DD). Default: config.")
    ] = None,
    repair_gaps: Annotated[bool, typer.Option(help="Request reported gaps again.")] = False,
    funding: Annotated[
        bool | None, typer.Option(help="Also fetch funding history. Default: config.")
    ] = None,
    config: ConfigOpt = None,
) -> None:
    """Download candles, fetching only what is not stored yet."""
    cfg = _setup(config)
    symbols = [s.upper() for s in symbol] if symbol else cfg.data.symbols
    tfs = [Timeframe.parse(t) for t in tf] if tf else cfg.data.timeframes
    since_date = dt.date.fromisoformat(since) if since else cfg.data.since
    since_ms = downloader.date_to_ms(since_date)
    want_funding = cfg.data.funding if funding is None else funding
    category = cfg.data.category

    store = MarketStore(cfg.data.dir)
    client = client_factory(cfg)
    failed = False
    try:
        for sym in symbols:
            if cfg.data.instruments:
                inst = downloader.update_instrument(client, store, category, sym)
                typer.echo(
                    f"{sym}: tick {inst.tick_size}, qty step {inst.qty_step}, "
                    f"min notional {inst.min_notional}"
                )
            for t in tfs:
                key = DatasetKey(category=category, symbol=sym, timeframe=t)
                r = downloader.update_dataset(client, store, key, since_ms, repair_gaps=repair_gaps)
                if r.info is None:
                    typer.echo(f"{key}: no data returned")
                    failed = True
                    continue
                gap_note = (
                    "0 gaps"
                    if not r.gaps
                    else f"{len(r.gaps)} gaps, {sum(g.missing for g in r.gaps)} candles missing"
                )
                typer.echo(
                    f"{key}: +{r.new_rows} new, {r.info.rows} total, "
                    f"{_fmt_ts(r.info.first_ts)} .. {_fmt_ts(r.info.last_ts)} UTC, {gap_note}"
                )
                for g in r.gaps[:5]:
                    typer.echo(f"    gap {_fmt_ts(g.start)} .. {_fmt_ts(g.end)} ({g.missing})")
            if want_funding and category == "linear":
                n = downloader.update_funding(client, store, category, sym, since_ms)
                typer.echo(f"{sym}: {n} funding rates stored")
    except RateLimitBanError as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(2) from e
    except LookupError as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(1) from e
    if failed:
        raise typer.Exit(1)


@data_app.command("status")
def data_status(config: ConfigOpt = None) -> None:
    """Show stored datasets, their coverage and gaps."""
    cfg = _setup(config)
    store = MarketStore(cfg.data.dir)
    infos = store.list_datasets()
    if not infos:
        typer.echo("no datasets stored; run `incubator data fetch`")
        return
    typer.echo(f"{'dataset':<26}{'rows':>9}  {'first (UTC)':<17} {'last (UTC)':<17} gaps")
    for i in infos:
        typer.echo(
            f"{i.key!s:<26}{i.rows:>9}  {_fmt_ts(i.first_ts):<17} "
            f"{_fmt_ts(i.last_ts):<17} {i.gaps} ({i.missing} missing)"
        )


def _parse_params(items: list[str] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in items or []:
        if "=" not in item:
            raise typer.BadParameter(f"expected key=value, got {item!r}", param_hint="--param")
        k, v = item.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def _fmt_metric(name: str, v: float | None) -> str:
    if v is None:
        return "n/a"
    if name in {"total_return", "cagr", "max_drawdown", "win_rate", "exposure", "buy_hold_return"}:
        return f"{v * 100:.2f}%"
    if name == "trades":
        return f"{int(v)}"
    return f"{v:,.2f}" if abs(v) >= 100 or name in {"avg_trade", "total_fees"} else f"{v:.3f}"


@app.command("strategies")
def strategies_list() -> None:
    """List available strategies and their parameters."""
    for name, cls in discover_strategies().items():
        typer.echo(
            f"{name}  v{cls.version}  [{cls.source_hash()}]  default {cls.timeframe} "
            f"{', '.join(cls.symbols)}"
        )
        for pname, field in cls.params_model.model_fields.items():
            extra = field.json_schema_extra if isinstance(field.json_schema_extra, dict) else {}
            sweep = extra.get("sweep")
            rng = f"  range {sweep['low']}..{sweep['high']}" if isinstance(sweep, dict) else ""
            typer.echo(f"    {pname} = {field.default}{rng}")


@app.command("backtest")
def backtest(
    strategy: Annotated[str, typer.Argument(help="Strategy name (see `incubator strategies`).")],
    symbol: Annotated[str | None, typer.Option("--symbol", "-s")] = None,
    tf: Annotated[str | None, typer.Option("--tf", "-t")] = None,
    since: Annotated[str | None, typer.Option(help="Start date (UTC, YYYY-MM-DD)")] = None,
    until: Annotated[str | None, typer.Option(help="End date, exclusive (UTC, YYYY-MM-DD)")] = None,
    param: Annotated[
        list[str] | None, typer.Option("--param", "-p", help="Strategy parameter key=value")
    ] = None,
    capital: Annotated[float, typer.Option(help="Initial capital, USDT")] = 10_000.0,
    leverage: Annotated[float, typer.Option()] = 1.0,
    fee_mult: Annotated[float, typer.Option(help="Multiply fees, e.g. 2 = doubled")] = 1.0,
    slippage_ticks: Annotated[int, typer.Option()] = 1,
    funding: Annotated[bool, typer.Option(help="Charge funding")] = True,
    show_trades: Annotated[int, typer.Option(help="Print the last N trades")] = 0,
    out: Annotated[Path | None, typer.Option(help="Write the full result as JSON")] = None,
    save: Annotated[bool, typer.Option(help="Store the run in the registry")] = True,
    config: ConfigOpt = None,
) -> None:
    """Backtest one strategy on stored candles and print its metrics."""
    cfg = _setup(config)
    try:
        cls = get_strategy(strategy)
        strat = cls(_parse_params(param))
    except (KeyError, ValueError) as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(1) from e
    sym = (symbol or cls.symbols[0]).upper()
    timeframe = Timeframe.parse(tf or cls.timeframe)
    key = DatasetKey(category=cfg.data.category, symbol=sym, timeframe=timeframe)
    store = MarketStore(cfg.data.dir)
    start = downloader.date_to_ms(dt.date.fromisoformat(since)) if since else None
    end = downloader.date_to_ms(dt.date.fromisoformat(until)) - 1 if until else None
    data = store.load_candles(key, start, end)
    instrument = store.get_instrument(cfg.data.category, sym)
    if data.empty or instrument is None:
        typer.echo(
            f"error: no stored data for {key}; run `incubator data fetch -s {sym} -t "
            f"{timeframe.value}`",
            err=True,
        )
        raise typer.Exit(1)
    bt_cfg = BacktestConfig(
        initial_capital=capital,
        leverage=leverage,
        fee_multiplier=fee_mult,
        slippage_ticks=slippage_ticks,
        funding=funding,
    )
    try:
        res = run_backtest(
            strat,
            data,
            symbol=sym,
            timeframe=timeframe,
            instrument=instrument,
            cfg=bt_cfg,
            funding=store.load_funding(cfg.data.category, sym),
        ).result
    except LookAheadError as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(1) from e

    typer.echo(
        f"{res.strategy} v{res.version} [{res.source_hash}] on {key}  "
        f"{_fmt_ts(res.start_ts)} .. {_fmt_ts(res.end_ts)} UTC"
    )
    typer.echo(f"params: {res.params}")
    width = max(len(k) for k in res.metrics)
    for k, v in res.metrics.items():
        typer.echo(f"  {k:<{width}}  {_fmt_metric(k, v)}")
    if res.rejected_orders:
        typer.echo(
            f"  rejected orders: {len(res.rejected_orders)} "
            f"(first: {res.rejected_orders[0].reject_reason})"
        )
    if show_trades:
        typer.echo(f"last {min(show_trades, len(res.trades))} trades:")
        for t in res.trades[-show_trades:]:
            typer.echo(
                f"  {t.side:<5} {_fmt_ts(t.entry_ts)} -> {_fmt_ts(t.exit_ts)}  "
                f"{t.entry_price:.2f} -> {t.exit_price:.2f}  qty {t.qty:g}  "
                f"net {t.net_pnl:+.2f}  ({t.exit_reason})"
            )
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(res.model_dump_json(indent=1), encoding="utf-8")
        typer.echo(f"result written to {out}")
    if save:
        reg = Registry(cfg.registry.path)
        try:
            ver = Evaluator(cfg, store, reg).register(cls, res.params, sym, timeframe)
            reg.save_run(res, ver.id, purpose="manual")
        finally:
            reg.close()
        typer.echo(f"saved run {res.run_id} under version #{ver.id} (stage {ver.stage})")


# ---------- evaluation and registry ----------


def _services(cfg: AppConfig) -> tuple[Evaluator, Registry]:
    reg = Registry(cfg.registry.path)
    return Evaluator(cfg, MarketStore(cfg.data.dir), reg), reg


def _fail(msg: str) -> typer.Exit:
    typer.echo(f"error: {msg}", err=True)
    return typer.Exit(1)


def _strategy_or_exit(name: str) -> StrategyClass:
    try:
        return get_strategy(name)
    except KeyError as e:
        raise _fail(str(e.args[0])) from e


def _progress(every: int = 10) -> Callable[[int, int], None]:
    state = {"last": -1}

    def show(done: int, total: int) -> None:
        pct = done * 100 // total
        if pct // every != state["last"] // every or done == total:
            state["last"] = pct
            typer.echo(f"  {done}/{total} done")

    return show


def _fmt_pct(v: object) -> str:
    return "n/a" if v is None else f"{float(v) * 100:+.1f}%"  # type: ignore[arg-type]


def _fmt_num(v: object, nd: int = 2) -> str:
    return "n/a" if v is None else f"{float(v):.{nd}f}"  # type: ignore[arg-type]


@app.command("sweep")
def sweep(
    strategy: Annotated[str, typer.Argument(help="Strategy name.")],
    symbol: Annotated[str | None, typer.Option("--symbol", "-s")] = None,
    tf: Annotated[str | None, typer.Option("--tf", "-t")] = None,
    method: Annotated[str, typer.Option(help="grid or random")] = "random",
    samples: Annotated[int, typer.Option(help="Parameter sets for random search")] = 100,
    points: Annotated[int, typer.Option(help="Values per parameter for grid search")] = 3,
    vary: Annotated[
        list[str] | None,
        typer.Option("--range", "-r", help="Sweep only this range: name=low:high[:step]"),
    ] = None,
    param: Annotated[
        list[str] | None, typer.Option("--param", "-p", help="Fix a parameter: key=value")
    ] = None,
    workers: Annotated[int | None, typer.Option(help="Worker processes")] = None,
    seed: Annotated[int | None, typer.Option()] = None,
    top: Annotated[int, typer.Option(help="Print the best N parameter sets")] = 10,
    config: ConfigOpt = None,
) -> None:
    """Backtest many parameter sets in parallel on the tuning period and store them."""
    cfg = _setup(config)
    cls = _strategy_or_exit(strategy)
    sym = (symbol or cls.symbols[0]).upper()
    timeframe = Timeframe.parse(tf or cls.timeframe)
    ev, reg = _services(cfg)
    try:
        try:
            sets = ev.param_sets(
                cls,
                method=method,
                ranges=vary or [],
                fixed=_parse_params(param),
                points=points,
                samples=samples,
                seed=seed,
            )
        except ValueError as e:
            raise _fail(str(e)) from e
        if not sets:
            raise _fail("no parameter sets to run")
        typer.echo(
            f"sweeping {cls.name} on {sym} {timeframe.value}: {len(sets)} parameter sets "
            f"({method}), holdout excluded"
        )
        try:
            info, pts = ev.sweep(
                cls, sym, timeframe, sets, method=method, workers=workers, on_done=_progress()
            )
        except MissingDataError as e:
            raise _fail(str(e)) from e
        obj = cfg.evaluation.objective
        errors = [p for p in pts if p.error]
        typer.echo(
            f"sweep #{info.id}: {len(pts)} runs in {info.seconds:.1f} s, {len(errors)} errors; "
            f"ranked by {obj} (min {cfg.evaluation.min_trades} trades)"
        )
        if errors:
            typer.echo(f"  first error: {errors[0].error}")
        ranked = []
        remaining = [p for p in pts if not p.error]
        for _ in range(top):
            b = best_point(remaining, obj, cfg.evaluation.min_trades)
            if b is None:
                break
            ranked.append(b)
            remaining = [p for p in remaining if p is not b]
        for i, p in enumerate(ranked, 1):
            m = p.metrics
            typer.echo(
                f"  {i:>2}. {obj} {_fmt_num(m.get(obj))}  return {_fmt_pct(m.get('total_return'))}"
                f"  dd {_fmt_pct(m.get('max_drawdown'))}  trades {int(m.get('trades') or 0)}"
                f"  {p.params}"
            )
        if not ranked:
            typer.echo("  no parameter set made enough trades to be ranked")
    finally:
        reg.close()


@app.command("walkforward")
def walkforward_cmd(
    strategy: Annotated[str, typer.Argument(help="Strategy name.")],
    symbol: Annotated[str | None, typer.Option("--symbol", "-s")] = None,
    tf: Annotated[str | None, typer.Option("--tf", "-t")] = None,
    samples: Annotated[int | None, typer.Option(help="Random parameter sets per fold")] = None,
    vary: Annotated[
        list[str] | None,
        typer.Option("--range", "-r", help="Search only this range: name=low:high[:step]"),
    ] = None,
    param: Annotated[
        list[str] | None, typer.Option("--param", "-p", help="Fix a parameter: key=value")
    ] = None,
    workers: Annotated[int | None, typer.Option(help="Worker processes")] = None,
    config: ConfigOpt = None,
) -> None:
    """Rolling train/test validation: tune on each train window, score on the next test window."""
    cfg = _setup(config)
    cls = _strategy_or_exit(strategy)
    sym = (symbol or cls.symbols[0]).upper()
    timeframe = Timeframe.parse(tf or cls.timeframe)
    ev, reg = _services(cfg)
    try:
        try:
            sets = ev.param_sets(
                cls,
                method="random",
                ranges=vary or [],
                fixed=_parse_params(param),
                samples=samples or cfg.evaluation.wf_samples,
            )
            typer.echo(
                f"walk-forward {cls.name} on {sym} {timeframe.value}: {cfg.evaluation.wf_folds} "
                f"folds, {len(sets)} parameter sets per fold, holdout excluded"
            )
            wf = ev.walkforward(
                cls, sym, timeframe, param_sets=sets, workers=workers, on_progress=typer.echo
            )
        except (ValueError, MissingDataError) as e:
            raise _fail(str(e)) from e
        ratio = (
            wf.oos_sharpe / wf.is_sharpe
            if wf.is_sharpe and wf.is_sharpe > 0 and wf.oos_sharpe is not None
            else None
        )
        typer.echo(
            f"walk-forward #{wf.id}: in-sample Sharpe {_fmt_num(wf.is_sharpe, 3)}, "
            f"out-of-sample Sharpe {_fmt_num(wf.oos_sharpe, 3)} (ratio {_fmt_num(ratio)}), "
            f"out-of-sample return {_fmt_pct(wf.oos_return)}"
        )
    finally:
        reg.close()


def _resolve_version(
    ev: Evaluator,
    reg: Registry,
    target: str,
    params: list[str] | None,
    symbol: str | None,
    tf: str | None,
) -> VersionInfo:
    """`#12` / `12` selects a stored version; a strategy name registers (or finds) one."""
    t = target.lstrip("#")
    if t.isdigit():
        v = reg.get_version(int(t))
        if v is None:
            raise _fail(f"no version #{t}; see `incubator report`")
        return v
    cls = _strategy_or_exit(target)
    try:
        return ev.register(
            cls,
            _parse_params(params),
            (symbol or cls.symbols[0]).upper(),
            Timeframe.parse(tf or cls.timeframe),
        )
    except ValueError as e:
        raise _fail(str(e)) from e


def _print_gate(g: GateResult) -> None:
    typer.echo(f"{g.gate} {'PASSED' if g.passed else 'FAILED'}")
    for c in g.checks:
        val = c.value
        if isinstance(val, float):
            shown: object = int(val) if val.is_integer() else _fmt_num(val, 4)
        else:
            shown = "n/a" if val is None else val
        mark = "ok  " if c.passed else "FAIL"
        typer.echo(
            f"  [{mark}] {c.name}: {shown} (needs {c.threshold or '-'})"
            + (f"  {c.detail}" if c.detail else "")
        )


@app.command("promote")
def promote(
    target: Annotated[str, typer.Argument(help="Strategy name, or a version id like 12")],
    param: Annotated[list[str] | None, typer.Option("--param", "-p")] = None,
    symbol: Annotated[str | None, typer.Option("--symbol", "-s")] = None,
    tf: Annotated[str | None, typer.Option("--tf", "-t")] = None,
    config: ConfigOpt = None,
) -> None:
    """Advance a strategy version one stage if the next gate passes."""
    cfg = _setup(config)
    ev, reg = _services(cfg)
    try:
        v = _resolve_version(ev, reg, target, param, symbol, tf)
        typer.echo(f"{v.label} on {v.symbol} {v.timeframe}: stage {v.stage}")
        try:
            out = ev.promote(v.id, on_progress=lambda m: typer.echo(f"  .. {m}"))
        except (ValueError, KeyError, RuntimeError, MissingDataError) as e:
            raise _fail(str(e.args[0] if e.args else e)) from e
        _print_gate(out.gate)
        if out.promoted:
            typer.echo(f"promoted {v.label}: {v.stage} -> {out.version.stage}")
            if out.deployed:
                typer.echo(f"deployed in paper on {', '.join(out.deployed)}")
            for sym, why in out.skipped.items():
                typer.echo(f"not deployed on {sym}: {why}")
        else:
            failed = ", ".join(c.name for c in out.gate.failed())
            typer.echo(f"not promoted: {out.gate.gate} failed on {failed}", err=True)
            raise typer.Exit(2)
    finally:
        reg.close()


@app.command("robustness")
def robustness_cmd(
    target: Annotated[str, typer.Argument(help="Strategy name, or a version id like 12")],
    param: Annotated[list[str] | None, typer.Option("--param", "-p")] = None,
    symbol: Annotated[str | None, typer.Option("--symbol", "-s")] = None,
    tf: Annotated[str | None, typer.Option("--tf", "-t")] = None,
    config: ConfigOpt = None,
) -> None:
    """Consistency and robustness report (the extra G2 checks). Never changes the stage."""
    cfg = _setup(config)
    ev, reg = _services(cfg)
    try:
        v = _resolve_version(ev, reg, target, param, symbol, tf)
        typer.echo(f"{v.label} on {v.symbol} {v.timeframe}: stage {v.stage}")
        try:
            rep = ev.robustness(v, on_progress=lambda m: typer.echo(f"  .. {m}"))
        except (ValueError, KeyError, RuntimeError, MissingDataError) as e:
            raise _fail(str(e.args[0] if e.args else e)) from e
        for sym, card in rep.scorecards.items():
            typer.echo(f"\n{sym}: consistency {'ok' if card.passed else 'FAILED'}")
            row = "  ".join(
                f"{_fmt_ts(q['start_ts'])[:7]}{'*' if q['holdout'] else ''} {q['ret'] * 100:+.1f}%"
                for q in card.quarters
            )
            typer.echo(f"  quarters (* = holdout): {row or 'none'}")
            if card.seasons:
                from incubator.evaluation.consistency import MONTH_NAMES

                months = "  ".join(
                    f"{MONTH_NAMES[m['month'] - 1]} {m['ret'] * 100:+.1f}%"
                    for m in card.seasons
                    if m["years"]
                )
                typer.echo(f"  calendar months (all years): {months}")
            for m in card.market_types:
                state = "not judged" if not m.judged else ("ok" if m.passed else "FAIL")
                typer.echo(
                    f"  market type {m.label:<8} {m.days:>4} days  {m.ret * 100:+.1f}%  {state}"
                )
            for c in card.checks:
                typer.echo(f"  [{'ok  ' if c.passed else 'FAIL'}] {c.name}: {c.value}")
        typer.echo(
            f"\ndeflated Sharpe {_fmt_num(rep.deflated_sharpe, 3)} over {rep.trials} trial(s); "
            f"Monte Carlo drawdown median {rep.mc_drawdown_median:.1%}, "
            f"95th percentile {rep.mc_drawdown_p95:.1%}"
        )
        for n in rep.neighbours:
            typer.echo(f"  neighbour {n.changed:<22} return {_fmt_pct(n.total_return)}")
        _print_gate(
            GateResult(version_id=v.id, gate="robustness", passed=rep.passed, checks=rep.checks)
        )
        if not rep.passed:
            raise typer.Exit(2)
    finally:
        reg.close()


@app.command("retire")
def retire(
    version_id: Annotated[int, typer.Argument(help="Version id (see `incubator report`)")],
    reason: Annotated[str, typer.Option(help="Why it is retired")] = "retired manually",
    config: ConfigOpt = None,
) -> None:
    """Retire a strategy version. Its history is kept."""
    cfg = _setup(config)
    ev, reg = _services(cfg)
    try:
        try:
            v = ev.retire(version_id, reason)
        except KeyError as e:
            raise _fail(str(e.args[0])) from e
        typer.echo(f"{v.label} is now {v.stage}")
    finally:
        reg.close()


@app.command("report")
def report(
    version_id: Annotated[
        int | None, typer.Argument(help="Show one version in detail; omit for the leaderboard")
    ] = None,
    stage: Annotated[str | None, typer.Option(help="Only versions in this stage")] = None,
    config: ConfigOpt = None,
) -> None:
    """Leaderboard of strategy versions, or the history of one version."""
    cfg = _setup(config)
    reg = Registry(cfg.registry.path)
    try:
        if version_id is None:
            versions = reg.list_versions(stage=stage)
            if not versions:
                typer.echo("no strategy versions registered yet; run a backtest first")
                return
            typer.echo(
                f"{'id':>4}  {'stage':<10} {'strategy':<20} {'symbol':<9}{'tf':<4} "
                f"{'return':>8} {'sharpe':>7} {'dd':>7} {'trades':>6}  runs"
            )
            for vi in versions:
                runs = reg.list_runs(version_id=vi.id)
                ref = next((r for r in runs if r.purpose == "g1"), None) or (
                    runs[0] if runs else None
                )
                m = ref.metrics if ref else {}
                typer.echo(
                    f"{vi.id:>4}  {vi.stage:<10} {vi.strategy + ' v' + vi.version:<20} "
                    f"{vi.symbol:<9}{vi.timeframe:<4} {_fmt_pct(m.get('total_return')):>8} "
                    f"{_fmt_num(m.get('sharpe')):>7} {_fmt_pct(m.get('max_drawdown')):>7} "
                    f"{int(m.get('trades') or 0):>6}  {len(runs)}"
                )
            return
        v = reg.get_version(version_id)
        if v is None:
            raise _fail(f"no version #{version_id}")
        typer.echo(f"{v.label}  {v.symbol} {v.timeframe}  stage {v.stage}")
        typer.echo(f"params: {v.params}")
        typer.echo("stage history:")
        for h in reg.stage_history(v.id):
            typer.echo(f"  {_fmt_ts(h.ts)}  {h.from_stage or '-'} -> {h.to_stage}  ({h.reason})")
        checks = reg.gate_checks(v.id)
        if checks:
            typer.echo("gate checks:")
            for g in checks:
                typer.echo(f"  {_fmt_ts(g.created_ts)}  ", nl=False)
                _print_gate(g)
        runs = reg.list_runs(version_id=v.id)
        typer.echo(f"runs ({len(runs)}):")
        for r in runs:
            m = r.metrics
            typer.echo(
                f"  {r.id}  {r.kind:<8} {r.purpose:<16} {r.symbol:<9} "
                f"{_fmt_ts(r.start_ts)[:10]}..{_fmt_ts(r.end_ts)[:10]}  "
                f"return {_fmt_pct(m.get('total_return'))}  trades {r.n_trades}"
            )
    finally:
        reg.close()


@app.command("dashboard")
def dashboard(
    port: Annotated[int, typer.Option(help="Port")] = 8000,
    host: Annotated[
        str, typer.Option(help="Interface; 0.0.0.0 only inside a container")
    ] = "127.0.0.1",
    config: ConfigOpt = None,
) -> None:
    """Serve the dashboard API (and the built web UI, if present), on 127.0.0.1 by default."""
    import uvicorn

    from incubator.dashboard.api import WEB_OUT, create_app

    cfg = _setup(config)
    if not WEB_OUT.is_dir():
        typer.echo(
            "web UI not built (cd web && npm install && npm run build); serving the API only"
        )
    typer.echo(f"dashboard on http://{host}:{port}  (API docs at /api/docs)")
    uvicorn.run(create_app(cfg), host=host, port=port, log_level="warning")


# ---------- paper trading and kill switch ----------

paper_app = typer.Typer(no_args_is_help=True, help="Paper trading on the Bybit demo account.")
app.add_typer(paper_app, name="paper")


def _make_exchange(simulate: bool) -> Any:
    from incubator.core.config import Secrets

    secrets = Secrets()  # refuses INCUBATOR_ENV=live
    if simulate:
        from incubator.paper.live_sim import LiveDataSimExchange

        return LiveDataSimExchange()
    from incubator.paper.bybit_adapter import BybitDemoAdapter

    if not (secrets.bybit_demo_key and secrets.bybit_demo_secret):
        raise _fail("BYBIT_DEMO_KEY and BYBIT_DEMO_SECRET are not set in .env")
    return BybitDemoAdapter(
        secrets.bybit_demo_key.get_secret_value(), secrets.bybit_demo_secret.get_secret_value()
    )


# Tests replace this to run the paper commands against a SimExchange.
exchange_factory: Callable[[bool], Any] = _make_exchange


@paper_app.command("start")
def paper_start(
    version: Annotated[
        list[int] | None, typer.Option("--version", "-v", help="Only these version ids")
    ] = None,
    simulate: Annotated[
        bool,
        typer.Option(help="Dry run: real public market data, fills simulated here, no keys"),
    ] = False,
    config: ConfigOpt = None,
) -> None:
    """Run every strategy in stage paper until stopped (Ctrl+C, `paper stop` or `kill`)."""
    import asyncio
    import contextlib
    import signal

    from incubator.core.alerts import Alerter
    from incubator.core.config import Secrets
    from incubator.paper.runner import PaperRunner, StartupError, offline_kill
    from incubator.risk import kill as killsw

    cfg = load_config(config)
    setup_logging("runner", cfg.logging.dir, cfg.logging.level)
    reg = Registry(cfg.registry.path)
    try:
        if killsw.runner_alive(reg):
            typer.echo("found a recent runner heartbeat; checking whether that runner is alive")
            if killsw.runner_still_beating(reg):
                raise _fail("a paper runner is already running")
        reg.clear_flag(killsw.STOP)
        ex = exchange_factory(simulate)
        pending = killsw.kill_requested(reg)
        if pending:
            # a kill was asked for while no runner was alive (e.g. just after a crash):
            # carry it out instead of trading
            reason = str(pending.get("reason", "kill"))
            typer.echo(f"a kill is pending ({reason}); flattening everything instead of starting")
            res = asyncio.run(offline_kill(reg, ex, reason))
            typer.echo(f"{'done' if res['ok'] else 'PROBLEMS'}: {res['detail']}")
            raise typer.Exit(0 if res["ok"] else 1)
        runner = PaperRunner(cfg, reg, ex, Alerter(reg, cfg.alerts, Secrets()), version_ids=version)
        typer.echo(
            f"paper runner starting on {ex.name}; stop with Ctrl+C or `incubator paper stop`"
        )

        async def main() -> str:
            # `docker compose stop` sends SIGTERM: stop as gracefully as on Ctrl+C
            with contextlib.suppress(NotImplementedError, AttributeError):  # Windows
                asyncio.get_running_loop().add_signal_handler(
                    signal.SIGTERM, runner.request_stop, "SIGTERM"
                )
            return await runner.run()

        try:
            reason = asyncio.run(main())
        except StartupError as e:
            raise _fail(str(e)) from e
        except KeyboardInterrupt:
            reason = "interrupted"
        typer.echo(f"paper runner stopped: {reason}")
    finally:
        reg.close()


@paper_app.command("stop")
def paper_stop(config: ConfigOpt = None) -> None:
    """Stop the runner gracefully. Positions stay open with their exchange-side stops."""
    import time as _time

    from incubator.risk import kill as killsw

    cfg = _setup(config)
    reg = Registry(cfg.registry.path)
    try:
        if not killsw.runner_alive(reg):
            typer.echo("no paper runner is running")
            return
        reg.set_flag(killsw.STOP, "1")
        for _ in range(60):
            if not killsw.runner_alive(reg, max_age_s=3):
                typer.echo("paper runner stopped")
                return
            _time.sleep(0.5)
        raise _fail("the runner did not stop within 30 s")
    finally:
        reg.close()


@paper_app.command("status")
def paper_status(config: ConfigOpt = None) -> None:
    """Paper strategies, their ledgers and the runner heartbeat."""
    from incubator.paper.ledger import Ledger
    from incubator.paper.store import PaperStore
    from incubator.risk import kill as killsw

    cfg = _setup(config)
    reg = Registry(cfg.registry.path)
    try:
        hb = killsw.runner_alive(reg)
        typer.echo(f"runner: {'running on ' + str(hb.get('exchange')) if hb else 'not running'}")
        store = PaperStore(reg)
        states = {st.deployment_id: st for st in store.list_strategies()}
        deps = store.list_deployments(active_only=False)
        shown = [d for d in deps if d.active or d.id in states]
        if not shown:
            typer.echo("  no deployments; promote a version to paper or run `paper deploy`")
        for d in shown:
            v = reg.get_version(d.version_id)
            name = (
                f"#{d.id} {v.strategy if v else '?'} v{v.version if v else '?'} (#{d.version_id})"
            )
            line = f"  {name} {d.symbol:<9}"
            st = states.get(d.id)
            if st is None:
                line += " not started yet"
            else:
                led = Ledger.from_state(st.ledger)
                line += (
                    f" {st.timeframe:<4} {st.status:<8} position {led.qty:g}  "
                    f"wallet {led.wallet:.2f}  run {st.run_id}"
                    + (f"  ({st.status_reason})" if st.status_reason else "")
                )
            if not d.active:
                line += f"  [undeployed: {d.reason}]"
            typer.echo(line)
    finally:
        reg.close()


@paper_app.command("reset")
def paper_reset(
    deployment_id: Annotated[int, typer.Argument(help="Deployment id (see `paper status`)")],
    force: Annotated[bool, typer.Option(help="Even if its ledger holds a position")] = False,
    config: ConfigOpt = None,
) -> None:
    """Forget a strategy's paper state so its next start begins fresh (history is kept)."""
    from incubator.paper.ledger import Ledger
    from incubator.paper.store import PaperStore
    from incubator.risk import kill as killsw

    cfg = _setup(config)
    reg = Registry(cfg.registry.path)
    try:
        if killsw.runner_alive(reg):
            raise _fail("stop the paper runner first")
        store = PaperStore(reg)
        st = store.load_strategy(deployment_id)
        if st is None:
            typer.echo(f"#{deployment_id} has no paper state")
            return
        if Ledger.from_state(st.ledger).qty != 0 and not force:
            raise _fail("its ledger holds a position; close it (incubator kill) or pass --force")
        reg.append_paper(st.run_id, status="stopped")
        store.delete_strategy(deployment_id)
        typer.echo(f"#{deployment_id} paper state reset (run {st.run_id} kept as history)")
    finally:
        reg.close()


@paper_app.command("deploy")
def paper_deploy(
    version_id: Annotated[int, typer.Argument(help="Version id, in stage paper")],
    symbol: Annotated[str, typer.Option("--symbol", "-s", help="Symbol to trade it on")],
    config: ConfigOpt = None,
) -> None:
    """Trade a paper version on one more symbol (one active deployment per symbol)."""
    from incubator.paper.store import PaperStore
    from incubator.risk import kill as killsw

    cfg = _setup(config)
    reg = Registry(cfg.registry.path)
    try:
        if killsw.runner_alive(reg):
            raise _fail("stop the paper runner first; it picks the deployment up when restarted")
        v = reg.get_version(version_id)
        if v is None:
            raise _fail(f"no version #{version_id}")
        if v.stage != "paper":
            raise _fail(f"{v.label} is in stage {v.stage}; only versions in stage paper deploy")
        try:
            d = PaperStore(reg).create_deployment(v.id, symbol.upper())
        except ValueError as e:
            raise _fail(str(e)) from e
        typer.echo(f"deployment #{d.id}: {v.label} on {d.symbol}")
    finally:
        reg.close()


@paper_app.command("undeploy")
def paper_undeploy(
    deployment_id: Annotated[int, typer.Argument(help="Deployment id (see `paper status`)")],
    force: Annotated[bool, typer.Option(help="Even if its ledger holds a position")] = False,
    config: ConfigOpt = None,
) -> None:
    """Stop trading a version on a symbol. Its paper history is kept. Refused while
    it has open orders; --force allows a ledger position, which then stays on the
    exchange: run `incubator kill` before deploying anything else on that symbol."""
    from incubator.paper.ledger import Ledger
    from incubator.paper.store import OPEN_STATUSES, PaperStore
    from incubator.risk import kill as killsw

    cfg = _setup(config)
    reg = Registry(cfg.registry.path)
    try:
        if killsw.runner_alive(reg):
            raise _fail("stop the paper runner first")
        store = PaperStore(reg)
        d = store.get_deployment(deployment_id)
        if d is None:
            raise _fail(f"no deployment #{deployment_id}")
        if not d.active:
            typer.echo(f"deployment #{d.id} is already undeployed")
            return
        open_orders = store.orders(d.id, statuses=OPEN_STATUSES)
        if open_orders:
            # nothing would track them after undeploy (--force does not cover this)
            raise _fail(
                f"it has {len(open_orders)} open order(s) on the exchange; "
                "run `incubator kill` (or start the runner to settle them) first"
            )
        st = store.load_strategy(d.id)
        if st and Ledger.from_state(st.ledger).qty != 0 and not force:
            raise _fail("its ledger holds a position; close it (incubator kill) or pass --force")
        store.deactivate_deployment(d.id, "undeployed by hand")
        if st:
            st.status, st.status_reason = "stopped", "undeployed"
            store.save_strategy(st)
            reg.append_paper(st.run_id, status="stopped")
        typer.echo(f"deployment #{d.id} ({d.symbol}) undeployed")
    finally:
        reg.close()


@paper_app.command("reset-kill")
def paper_reset_kill(config: ConfigOpt = None) -> None:
    """Clear a pending kill flag (only when you have checked the account yourself)."""
    from incubator.risk import kill as killsw

    cfg = _setup(config)
    reg = Registry(cfg.registry.path)
    reg.clear_flag(killsw.KILL)
    reg.close()
    typer.echo("kill flag cleared")


@app.command("kill")
def kill_cmd(
    reason: Annotated[str, typer.Option(help="Recorded with the kill event")] = "manual kill",
    timeout: Annotated[float, typer.Option(help="Seconds to wait for the runner")] = 20.0,
    config: ConfigOpt = None,
) -> None:
    """Kill switch: cancel all incubator orders, close all incubator positions, stop the runner."""
    import asyncio
    import json as _json
    import time as _time

    from incubator.paper.runner import offline_kill
    from incubator.risk import kill as killsw

    cfg = _setup(config)
    reg = Registry(cfg.registry.path)
    try:
        t0 = _time.perf_counter()
        if killsw.runner_alive(reg):
            requested = killsw.request_kill(reg, reason, "cli")
            typer.echo("kill requested; waiting for the runner to flatten everything")
            while _time.perf_counter() - t0 < timeout:
                done = reg.get_flag(killsw.KILL_DONE)
                if done and done[1] >= requested:
                    res = _json.loads(done[0])
                    break
                _time.sleep(0.2)
            else:
                raise _fail(f"the runner did not confirm within {timeout:g} s; check the account")
        else:
            typer.echo("no runner is running; flattening directly")
            killsw.request_kill(reg, reason, "cli")
            res = asyncio.run(offline_kill(reg, exchange_factory(False), reason))
        took = _time.perf_counter() - t0
        typer.echo(f"{'done' if res['ok'] else 'PROBLEMS'}: {res['detail']} ({took:.1f} s)")
        if not res["ok"]:
            raise typer.Exit(1)
    finally:
        reg.close()


def main() -> None:
    app()


if __name__ == "__main__":
    main()
