"""TOML configuration loading."""

import os
import tomllib
from pathlib import Path

from platformdirs import user_config_path

from avr.config.models import Settings

DEFAULT_CONFIG = user_config_path("auto-vote", appauthor=False) / "config.toml"


def load_settings(path: Path | None = None) -> Settings:
    """Load TOML values and apply AVR-prefixed environment overrides."""
    config = path or Path(os.environ.get("AVR_CONFIG", DEFAULT_CONFIG))
    values = (
        tomllib.loads(config.read_text(encoding="utf-8"))
        if config.exists()
        else {}
    )
    file_settings = Settings(**values)
    environment_settings = Settings()
    updates = {
        field_name: getattr(environment_settings, field_name)
        for field_name in environment_settings.model_fields_set
        if field_name not in ("retry", "captcha")
    }
    if "retry" in environment_settings.model_fields_set:
        retry_updates = {
            field_name: getattr(environment_settings.retry, field_name)
            for field_name in environment_settings.retry.model_fields_set
        }
        updates["retry"] = file_settings.retry.model_copy(update=retry_updates)
    if "captcha" in environment_settings.model_fields_set:
        captcha_updates = {
            field_name: getattr(environment_settings.captcha, field_name)
            for field_name in environment_settings.captcha.model_fields_set
        }
        updates["captcha"] = file_settings.captcha.model_copy(
            update=captcha_updates
        )
    return file_settings.model_copy(update=updates)


def write_default(path: Path = DEFAULT_CONFIG) -> Path:
    """Create a documented minimal configuration if absent."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(
            (
                'logging_level = "INFO"\nhttp_timeout_seco'
                "nds = 20\nbrowser_headless = false\n"
            ),
            encoding="utf-8",
        )
    return path
