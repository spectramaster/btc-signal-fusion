"""
Configuration — all API keys via environment variables.
Falls back to simulated data when keys are missing.
"""
import os
import re
from pydantic_settings import BaseSettings
from pydantic import Field
from typing import Optional


class Settings(BaseSettings):
    # ── Server ──
    host: str = "0.0.0.0"
    port: int = 8000
    debug: bool = True

    # ── Language ("en" or "zh") ──
    language: str = "en"

    # ── API Keys (all optional — graceful fallback to simulated) ──
    coinglass_api_key: Optional[str] = None
    cryptoquant_api_key: Optional[str] = None
    # Deribit public API needs no key
    # Alternative.me needs no key

    # ── Signal Engine Weights ──
    weight_onchain: float = 0.40
    weight_derivatives: float = 0.35
    weight_macro: float = 0.25

    # ── Data Refresh Intervals (seconds) ──
    refresh_interval_onchain: int = 300      # 5 min
    refresh_interval_derivatives: int = 60   # 1 min
    refresh_interval_macro: int = 600        # 10 min

    # ── Signal Thresholds ──
    bullish_threshold: float = 60.0
    bearish_threshold: float = 40.0

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8"}


settings = Settings()

# ── .env persistence ──
_ENV_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")


def save_setting(key: str, value: str) -> None:
    """Write a setting to the .env file. Creates the file if needed."""
    key_upper = key.upper()
    lines = []
    found = False

    if os.path.exists(_ENV_PATH):
        with open(_ENV_PATH, "r", encoding="utf-8") as f:
            lines = f.readlines()

    for i, line in enumerate(lines):
        if re.match(rf"^#?\s*{re.escape(key_upper)}\s*=", line):
            lines[i] = f"{key_upper}={value}\n"
            found = True
            break

    if not found:
        if lines and not lines[-1].endswith("\n"):
            lines.append("\n")
        lines.append(f"{key_upper}={value}\n")

    with open(_ENV_PATH, "w", encoding="utf-8") as f:
        f.writelines(lines)
