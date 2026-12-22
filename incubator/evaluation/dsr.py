"""Deflated Sharpe ratio (Bailey & Lopez de Prado, "The Deflated Sharpe Ratio",
2014): the probability that a strategy's true Sharpe is above zero, after
correcting for how many parameter sets were tried, the spread of their Sharpes,
and the skew and fat tails of the returns. Picking the best of many trials
inflates its Sharpe; this undoes that.

All Sharpe values here are per observation (per bar), not annualised.
"""

from __future__ import annotations

import math
from statistics import NormalDist

EULER_GAMMA = 0.5772156649

_N = NormalDist()


def expected_max_sharpe(n_trials: int, trials_sr_var: float) -> float:
    """Expected best Sharpe among `n_trials` unskilled trials (SR0)."""
    if n_trials <= 1 or trials_sr_var <= 0:
        return 0.0
    g = EULER_GAMMA
    return math.sqrt(trials_sr_var) * (
        (1 - g) * _N.inv_cdf(1 - 1 / n_trials) + g * _N.inv_cdf(1 - 1 / (n_trials * math.e))
    )


def deflated_sharpe(
    sr: float,
    n_obs: int,
    skew: float,
    kurtosis: float,
    n_trials: int,
    trials_sr_var: float,
) -> float:
    """`kurtosis` is the non-excess (Pearson) value: 3 for normal returns."""
    if n_obs < 2:
        return 0.0
    sr0 = expected_max_sharpe(n_trials, trials_sr_var)
    denom = 1 - skew * sr + (kurtosis - 1) / 4 * sr**2
    if denom <= 0:
        return 0.0
    return _N.cdf((sr - sr0) * math.sqrt(n_obs - 1) / math.sqrt(denom))
