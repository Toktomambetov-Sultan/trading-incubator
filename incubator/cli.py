"""Command-line interface: `incubator <group> <command>`."""

from __future__ import annotations

import datetime as dt
import logging
from pathlib import Path
from typing import Annotated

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


def main() -> None:
    app()


if __name__ == "__main__":
    main()
