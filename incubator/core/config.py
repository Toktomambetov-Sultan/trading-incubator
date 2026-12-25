"""Configuration: YAML file for behaviour, environment / .env for secrets.

v1 safety rules enforced here:
- The environment defaults to demo, and v1 refuses to load with INCUBATOR_ENV=live.
- Only demo key variables exist on the settings object; live keys are never read.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from incubator.core.models import Category
from incubator.core.timeframes import Timeframe

DEFAULT_CONFIG = Path("config/default.yaml")


class DataConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dir: Path = Path("data")
    category: Category = "linear"
    symbols: list[str] = Field(default_factory=lambda: ["BTCUSDT", "ETHUSDT"], min_length=1)
    timeframes: list[Timeframe] = Field(
        default_factory=lambda: [Timeframe.H1, Timeframe.M15], min_length=1
    )
    since: dt.date = dt.date(2022, 1, 1)
    funding: bool = True
    instruments: bool = True

    @field_validator("symbols")
    @classmethod
    def _upper(cls, v: list[str]) -> list[str]:
        return [s.strip().upper() for s in v]

    @field_validator("timeframes", mode="before")
    @classmethod
    def _parse_tfs(cls, v: Any) -> Any:
        if isinstance(v, list):
            return [Timeframe.parse(x) if isinstance(x, str) else x for x in v]
        return v


class BybitConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_interval: float = Field(default=0.1, ge=0)
    timeout: float = Field(default=10, gt=0)
    max_retries: int = Field(default=5, ge=0)


class LoggingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dir: Path = Path("logs")
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"


class RegistryConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: Path = Path("data/registry.db")


class EvaluationConfig(BaseModel):
    """How sweeps and validation runs are done."""

    model_config = ConfigDict(extra="forbid")

    holdout_fraction: float = Field(default=0.2, ge=0, lt=1)
    # consistency (default): steady across calendar periods; see evaluation/consistency.py
    objective: Literal[
        "consistency", "sharpe", "sortino", "calmar", "total_return", "cagr", "profit_factor"
    ] = "consistency"
    min_trades: int = Field(default=10, ge=0)  # a sweep point with fewer trades is not ranked
    workers: int | None = Field(default=None, ge=1)  # None = CPU count - 1
    wf_folds: int = Field(default=5, ge=1)
    wf_train_ratio: float = Field(default=3.0, gt=0)
    wf_samples: int = Field(default=40, ge=1)  # random parameter sets tried per fold
    seed: int = 0


class GatesConfig(BaseModel):
    """Promotion thresholds. Starting values from the spec; tune them on real results."""

    model_config = ConfigDict(extra="forbid")

    g1_min_trades: int = 100
    g1_min_years: float = 2.0
    g1_min_profit_factor: float = 1.2
    g1_max_drawdown: float = 0.25
    g2_min_wf_ratio: float = 0.5
    g2_fee_multiplier: float = 2.0
    g2_min_symbols: int = 2
    g2_symbols: list[str] | None = None  # None = data.symbols
    # consistency over time (whole history, per symbol): calendar quarters
    g2_min_profitable_quarters: float = 0.60
    g2_max_quarter_profit_share: float = 0.30
    g2_worst_quarter: float = -0.10
    # market types: each day labelled by the symbol's trailing return
    g2_min_regime_return: float = -0.02
    g2_regime_window_days: int = 30
    g2_regime_threshold: float = 0.10
    g2_regime_min_days: int = 30
    # seasonality: profit summed per calendar month (all Januaries, all Februaries, ...)
    g2_max_calendar_month_share: float = 0.25
    g2_min_profitable_calendar_months: float = 0.5
    # luck and fragility (version's own symbol)
    g2_min_deflated_sharpe: float = 0.90
    g2_min_neighbours_profitable: float = 0.70
    g2_min_neighbour_ratio: float = 0.5
    g2_max_mc_drawdown: float = 0.35
    g2_mc_samples: int = 1000

    @field_validator("g2_symbols")
    @classmethod
    def _upper(cls, v: list[str] | None) -> list[str] | None:
        return [s.strip().upper() for s in v] if v else v


class PaperConfig(BaseModel):
    """Paper trading on the Bybit demo account."""

    model_config = ConfigDict(extra="forbid")

    capital_per_strategy: float = Field(default=1000.0, gt=0)  # virtual USDT per strategy
    leverage: float = Field(default=1.0, ge=1, le=10)  # set on each symbol at start
    history_bars: int = Field(default=2000, ge=100)  # bars kept for indicators
    fill_poll_seconds: float = Field(default=5.0, gt=0)
    reconcile_seconds: float = Field(default=180.0, gt=0)
    control_poll_seconds: float = Field(default=0.5, gt=0)  # kill / stop flag checks
    max_api_errors: int = Field(default=5, ge=1)  # consecutive errors -> kill switch
    bar_grace_seconds: float = Field(default=20.0, ge=0)  # wait for the WS bar before REST


class RiskConfig(BaseModel):
    """Per-strategy limits, enforced between strategy and exchange."""

    model_config = ConfigDict(extra="forbid")

    max_position_pct: float = Field(default=1.0, gt=0)  # notional / allocated capital
    max_leverage: float = Field(default=1.0, ge=1)  # notional / strategy equity
    max_orders_per_minute: int = Field(default=10, ge=1)
    daily_loss_limit: float = Field(default=0.05, gt=0, lt=1)  # pauses until next UTC day
    max_drawdown: float = Field(default=0.20, gt=0, lt=1)  # retires the strategy
    account_max_drawdown: float = Field(default=0.10, gt=0, lt=1)  # all strategies -> kill
    require_stop_loss: bool = True


class AlertsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    telegram: bool = True  # used only if TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are set
    fills: bool = True
    daily_summary: bool = True


class AppConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allow_live: bool = False
    data: DataConfig = Field(default_factory=DataConfig)
    bybit: BybitConfig = Field(default_factory=BybitConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    registry: RegistryConfig = Field(default_factory=RegistryConfig)
    evaluation: EvaluationConfig = Field(default_factory=EvaluationConfig)
    gates: GatesConfig = Field(default_factory=GatesConfig)
    paper: PaperConfig = Field(default_factory=PaperConfig)
    risk: RiskConfig = Field(default_factory=RiskConfig)
    alerts: AlertsConfig = Field(default_factory=AlertsConfig)


class Secrets(BaseSettings):
    """Values from environment variables or .env. Never logged or displayed."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    incubator_env: Literal["demo", "live"] = "demo"
    bybit_demo_key: SecretStr | None = None
    bybit_demo_secret: SecretStr | None = None
    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: str | None = None

    @field_validator("incubator_env")
    @classmethod
    def _v1_demo_only(cls, v: str) -> str:
        if v == "live":
            raise ValueError("INCUBATOR_ENV=live is not supported in v1; live trading is disabled")
        return v


def load_config(path: Path | None = None) -> AppConfig:
    """Load the YAML config. With no path, use config/default.yaml if it exists."""
    path = path or DEFAULT_CONFIG
    if not path.exists():
        if path == DEFAULT_CONFIG:
            return AppConfig()
        raise FileNotFoundError(f"config file not found: {path}")
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: top level must be a mapping")
    if raw.get("allow_live"):
        raise ValueError(f"{path}: allow_live is not supported in v1")
    return AppConfig.model_validate(raw)
