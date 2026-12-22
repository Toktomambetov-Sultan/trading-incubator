"""Performance metrics for one run.

Returns are per bar; annualisation uses 365 days (crypto trades every day).
Ratios that are undefined (no losing trades, zero volatility) are None.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np

from incubator.core.models import Trade
from incubator.core.timeframes import Timeframe
from incubator.evaluation.consistency import period_buckets, period_stats

YEAR_MS = 365 * 24 * 3_600_000


def max_drawdown(equity: np.ndarray) -> float:
    """Largest peak-to-trough fall as a fraction (0.25 = -25%), reported positive."""
    if len(equity) == 0:
        return 0.0
    peak = np.maximum.accumulate(equity)
    dd = 1 - equity / peak
    return float(dd.max())


def drawdown_series(equity: np.ndarray) -> np.ndarray:
    peak = np.maximum.accumulate(equity)
    return np.asarray(equity / peak - 1)


def _none_if_bad(x: float) -> float | None:
    return None if (x is None or math.isnan(x) or math.isinf(x)) else float(x)


def compute_metrics(
    *,
    ts: np.ndarray,
    equity: np.ndarray,
    position: np.ndarray,
    trades: Sequence[Trade],
    timeframe: Timeframe,
    initial_capital: float,
    benchmark_start: float,
    benchmark_end: float,
) -> dict[str, float | None]:
    final = float(equity[-1]) if len(equity) else initial_capital
    total_return = final / initial_capital - 1
    years = (int(ts[-1]) - int(ts[0]) + timeframe.ms) / YEAR_MS if len(ts) else 0.0
    cagr = (final / initial_capital) ** (1 / years) - 1 if years > 0 and final > 0 else math.nan

    eq = np.concatenate([[initial_capital], equity])
    rets = np.diff(eq) / eq[:-1]
    per_year = YEAR_MS / timeframe.ms
    sd = rets.std(ddof=1) if len(rets) > 1 else 0.0
    sharpe = rets.mean() / sd * math.sqrt(per_year) if sd > 0 else math.nan
    downside = np.minimum(rets, 0)
    dsd = math.sqrt((downside**2).mean()) if len(rets) else 0.0
    sortino = rets.mean() / dsd * math.sqrt(per_year) if dsd > 0 else math.nan
    mdd = max_drawdown(eq)
    calmar = cagr / mdd if mdd > 0 and not math.isnan(cagr) else math.nan

    pnl = np.array([t.net_pnl for t in trades], dtype="float64")
    wins, losses = pnl[pnl > 0], pnl[pnl < 0]
    profit_factor = wins.sum() / -losses.sum() if len(losses) else math.nan

    consistency = period_stats(period_buckets(ts, equity, initial_capital))
    return {
        **consistency,
        "total_return": total_return,
        "cagr": _none_if_bad(cagr),
        "max_drawdown": mdd,
        "sharpe": _none_if_bad(sharpe),
        "sortino": _none_if_bad(sortino),
        "calmar": _none_if_bad(calmar),
        "trades": float(len(trades)),
        "win_rate": _none_if_bad(len(wins) / len(pnl)) if len(pnl) else None,
        "profit_factor": _none_if_bad(profit_factor),
        "avg_trade": _none_if_bad(float(pnl.mean())) if len(pnl) else None,
        "total_fees": float(sum(t.fees for t in trades)),
        "total_funding": float(sum(t.funding for t in trades)),
        "exposure": float((position != 0).mean()) if len(position) else 0.0,
        "final_equity": final,
        "buy_hold_return": benchmark_end / benchmark_start - 1,
        "years": years,
    }
