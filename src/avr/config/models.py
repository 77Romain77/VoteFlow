"""Validated application settings."""

from pathlib import Path
from typing import Literal

from platformdirs import user_data_path
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class RetrySettings(BaseModel):
    """Bounded exponential retry settings."""

    maximum_attempts: int = Field(3, ge=1, le=10)
    base_delay_seconds: float = Field(2, gt=0)
    maximum_delay_seconds: float = Field(60, gt=0)


class CaptchaSettings(BaseModel):
    """Opt-in provider selection; credentials never belong in settings."""

    model_config = {"extra": "forbid"}
    provider: Literal["2captcha"] | None = None
    timeout_seconds: float = Field(180, ge=10, le=240)
    poll_interval_seconds: float = Field(5, ge=5, le=30)


class Settings(BaseSettings):
    """Environment-overridable AVR settings."""

    model_config = SettingsConfigDict(
        env_prefix="AVR_", env_nested_delimiter="__"
    )
    database_path: Path = (
        user_data_path("auto-vote", appauthor=False) / "avr.sqlite3"
    )
    http_timeout_seconds: float = Field(20, gt=0)
    browser_timeout_seconds: float = Field(30, gt=0)
    browser_headless: bool = False
    manual_timeout_seconds: float = Field(180, ge=0, le=1800)
    browser_channel: str | None = None
    browser_executable_path: Path | None = None
    logging_level: str = "INFO"
    poll_interval_seconds: float = Field(30, ge=1)
    retry: RetrySettings = RetrySettings()
    captcha: CaptchaSettings = CaptchaSettings()
