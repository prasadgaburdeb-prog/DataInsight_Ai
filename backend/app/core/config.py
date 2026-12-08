"""Application configuration loaded from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# Load backend/.env if present (never required for unit tests; secrets stay server-side).
_BACKEND_DIR = Path(__file__).resolve().parents[2]
load_dotenv(_BACKEND_DIR / ".env")


def _get_int_env(name: str, default: int, minimum: int = 1) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"Environment variable {name} must be an integer.") from exc
    if value < minimum:
        raise ValueError(f"Environment variable {name} must be >= {minimum}.")
    return value


@dataclass(frozen=True)
class AnalyticsLimits:
    """Configurable upload and dataset dimension limits (SRS Section 5.1)."""

    max_upload_size_mb: int = 10
    max_rows: int = 500_000
    max_columns: int = 100

    @property
    def max_upload_size_bytes(self) -> int:
        return self.max_upload_size_mb * 1024 * 1024


def get_analytics_limits() -> AnalyticsLimits:
    """Build AnalyticsLimits from environment variables with SRS defaults."""
    return AnalyticsLimits(
        max_upload_size_mb=_get_int_env("MAX_UPLOAD_SIZE_MB", 10, minimum=1),
        max_rows=_get_int_env("MAX_ROWS", 500_000, minimum=1),
        max_columns=_get_int_env("MAX_COLUMNS", 100, minimum=1),
    )
