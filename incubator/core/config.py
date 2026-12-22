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


class AppConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allow_live: bool = False
    data: DataConfig = Field(default_factory=DataConfig)
    bybit: BybitConfig = Field(default_factory=BybitConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)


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
