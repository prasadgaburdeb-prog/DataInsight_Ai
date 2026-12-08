"""Application configuration loaded from backend environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# Load backend/.env if present (secrets remain server-side only).
_BACKEND_DIR = Path(__file__).resolve().parents[2]
load_dotenv(_BACKEND_DIR / ".env")

_PLACEHOLDER_PREFIXES = ("your_", "replace_", "changeme")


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


def _is_placeholder(value: str) -> bool:
    lowered = value.strip().lower()
    return not lowered or any(lowered.startswith(prefix) for prefix in _PLACEHOLDER_PREFIXES)


@dataclass(frozen=True)
class AnalyticsLimits:
    """Configurable upload and dataset dimension limits (SRS Section 5.1)."""

    max_upload_size_mb: int = 10
    max_rows: int = 500_000
    max_columns: int = 100

    @property
    def max_upload_size_bytes(self) -> int:
        return self.max_upload_size_mb * 1024 * 1024


@dataclass(frozen=True)
class GeminiConfig:
    """Server-side Gemini API configuration.

    Model ID and API key must come from environment variables and are never hardcoded.
    """

    api_key: str
    model: str
    max_tool_calls: int = 5
    timeout_seconds: int = 30

    def __repr__(self) -> str:
        # Never expose api_key in repr or logs.
        return (
            f"GeminiConfig(api_key='***REDACTED***', model={self.model!r}, "
            f"max_tool_calls={self.max_tool_calls}, timeout_seconds={self.timeout_seconds})"
        )


def get_analytics_limits() -> AnalyticsLimits:
    """Build AnalyticsLimits from environment variables with SRS defaults."""
    return AnalyticsLimits(
        max_upload_size_mb=_get_int_env("MAX_UPLOAD_SIZE_MB", 10, minimum=1),
        max_rows=_get_int_env("MAX_ROWS", 500_000, minimum=1),
        max_columns=_get_int_env("MAX_COLUMNS", 100, minimum=1),
    )


def get_gemini_config() -> GeminiConfig:
    """Load Gemini configuration from backend environment variables."""
    api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    model = (os.getenv("GEMINI_MODEL") or "").strip()

    if _is_placeholder(api_key):
        raise ValueError(
            "GEMINI_API_KEY is not configured. Set a valid key in backend/.env."
        )
    if _is_placeholder(model):
        raise ValueError(
            "GEMINI_MODEL is not configured. Set an available Gemini model ID in backend/.env."
        )

    return GeminiConfig(
        api_key=api_key,
        model=model,
        max_tool_calls=_get_int_env("MAX_TOOL_CALLS", 5, minimum=1),
        timeout_seconds=_get_int_env("GEMINI_TIMEOUT_SECONDS", 30, minimum=1),
    )


def get_cors_origins() -> list[str]:
    """Return explicit CORS origins from CORS_ORIGINS (never wildcard '*')."""
    raw = os.getenv("CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173")
    origins = [origin.strip().rstrip("/") for origin in raw.split(",") if origin.strip()]
    if not origins:
        origins = ["http://localhost:5173", "http://127.0.0.1:5173"]
    if "*" in origins:
        raise ValueError(
            "Wildcard '*' is not permitted in CORS_ORIGINS. Specify explicit origins."
        )
    return origins

