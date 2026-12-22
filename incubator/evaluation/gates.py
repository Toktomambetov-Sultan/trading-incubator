"""Promotion gates: pure checks on already computed metrics.

G1  backtest   -> validation   (tuning-period backtest)
G2  validation -> paper        (walk-forward, holdout, fees doubled, symbols, plus the
                               robustness checks: consistency, deflated Sharpe,
                               neighbours, Monte Carlo drawdown)
G3  paper      -> live         owner decision; disabled in v1
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from incubator.core.config import GatesConfig
from incubator.registry.repo import GateCheck, GateResult

NEXT_STAGE = {"backtest": "validation", "validation": "paper", "paper": "live"}
GATE_FOR = {"backtest": "G1", "validation": "G2", "paper": "G3"}


def _num(m: Mapping[str, Any], key: str) -> float | None:
    v = m.get(key)
    return None if v is None else float(v)


def _ge(name: str, value: float | None, threshold: float, detail: str = "") -> GateCheck:
    return GateCheck(
        name=name,
        passed=value is not None and value >= threshold,
        value=value,
        threshold=f">= {threshold:g}",
        detail=detail,
    )


def g1(version_id: int, m: Mapping[str, Any], cfg: GatesConfig) -> GateResult:
    """Backtest on the tuning period, after fees and slippage."""
    ret = _num(m, "total_return")
    mdd = _num(m, "max_drawdown")
    checks = [
        _ge("trades", _num(m, "trades"), cfg.g1_min_trades),
        _ge("years of data", _num(m, "years"), cfg.g1_min_years),
        GateCheck(
            name="total return",
            passed=ret is not None and ret > 0,
            value=ret,
            threshold="> 0",
        ),
        _ge("profit factor", _num(m, "profit_factor"), cfg.g1_min_profit_factor),
        GateCheck(
            name="max drawdown",
            passed=mdd is not None and mdd <= cfg.g1_max_drawdown,
            value=mdd,
            threshold=f"<= {cfg.g1_max_drawdown:g}",
        ),
    ]
    return GateResult(
        version_id=version_id, gate="G1", passed=all(c.passed for c in checks), checks=checks
    )


def g2(
    version_id: int,
    *,
    is_sharpe: float | None,
    oos_sharpe: float | None,
    holdout: Mapping[str, Any],
    fees_doubled: Mapping[str, Any],
    by_symbol: Mapping[str, Mapping[str, Any]],
    cfg: GatesConfig,
    extra_checks: Sequence[GateCheck] = (),
) -> GateResult:
    if is_sharpe is None or is_sharpe <= 0:
        wf = GateCheck(
            name="walk-forward OOS/IS Sharpe",
            passed=False,
            value=None,
            threshold=f">= {cfg.g2_min_wf_ratio:g}",
            detail=f"in-sample Sharpe is {is_sharpe}; it must be positive",
        )
    else:
        ratio = None if oos_sharpe is None else oos_sharpe / is_sharpe
        wf = _ge(
            "walk-forward OOS/IS Sharpe",
            ratio,
            cfg.g2_min_wf_ratio,
            f"in-sample {is_sharpe:.3f}, out-of-sample "
            + ("n/a" if oos_sharpe is None else f"{oos_sharpe:.3f}"),
        )
    h = _num(holdout, "total_return")
    f2 = _num(fees_doubled, "total_return")
    profitable = sorted(s for s, m in by_symbol.items() if (_num(m, "total_return") or 0) > 0)
    checks = [
        wf,
        GateCheck(name="holdout return", passed=h is not None and h > 0, value=h, threshold="> 0"),
        GateCheck(
            name=f"return with fees x{cfg.g2_fee_multiplier:g}",
            passed=f2 is not None and f2 > 0,
            value=f2,
            threshold="> 0",
        ),
        GateCheck(
            name="profitable symbols",
            passed=len(profitable) >= cfg.g2_min_symbols,
            value=len(profitable),
            threshold=f">= {cfg.g2_min_symbols}",
            detail=", ".join(
                f"{s} {(_num(m, 'total_return') or 0) * 100:+.1f}%" for s, m in by_symbol.items()
            ),
        ),
        *extra_checks,
    ]
    return GateResult(
        version_id=version_id, gate="G2", passed=all(c.passed for c in checks), checks=checks
    )


def g3_disabled(version_id: int) -> GateResult:
    return GateResult(
        version_id=version_id,
        gate="G3",
        passed=False,
        checks=[
            GateCheck(
                name="live trading",
                passed=False,
                detail="paper -> live is an owner decision and live trading is disabled in v1",
            )
        ],
    )
