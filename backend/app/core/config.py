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


def _get_bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    lowered = raw.strip().lower()
    if lowered in {"1", "true", "yes", "on"}:
        return True
    if lowered in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"Environment variable {name} must be a boolean (true/false).")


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
    max_tool_calls: int = 8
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
        max_tool_calls=_get_int_env("MAX_TOOL_CALLS", 8, minimum=1),
        timeout_seconds=_get_int_env("GEMINI_TIMEOUT_SECONDS", 30, minimum=1),
    )


@dataclass(frozen=True)
class PersistenceConfig:
    """SQLite database, disk storage, retention, and auth token configuration."""

    database_url: str
    storage_dir: Path
    session_retention_hours: int = 24
    auth_token_ttl_hours: int = 24
    admin_usernames: frozenset[str] = frozenset()


def _parse_admin_usernames(raw: str | None) -> frozenset[str]:
    if not raw:
        return frozenset()
    return frozenset(name.strip().lower() for name in raw.split(",") if name.strip())


def _resolve_backend_path(raw_path: str) -> Path:
    path = Path(raw_path)
    if path.is_absolute():
        return path
    return (_BACKEND_DIR / path).resolve()


def normalize_database_url(raw_url: str) -> str:
    """Resolve relative SQLite file paths against backend/ for CWD-independent execution."""
    url = raw_url.strip()
    if not url:
        url = "sqlite:///./data/datainsight.db"
    if url.startswith("sqlite:///") and url != "sqlite:///:memory:":
        file_part = url[len("sqlite:///") :]
        if file_part.startswith("./") or file_part.startswith("../") or (
            not Path(file_part).is_absolute() and not file_part.startswith("/")
        ):
            resolved = _resolve_backend_path(file_part)
            return f"sqlite:///{resolved.as_posix()}"
    return url


def get_persistence_config(
    *,
    database_url: str | None = None,
    storage_dir: str | Path | None = None,
    admin_usernames: frozenset[str] | set[str] | list[str] | tuple[str, ...] | None = None,
) -> PersistenceConfig:
    """Build PersistenceConfig from environment variables with safe defaults."""
    raw_db = database_url if database_url is not None else os.getenv("DATABASE_URL", "sqlite:///./data/datainsight.db")
    raw_storage = (
        str(storage_dir)
        if storage_dir is not None
        else os.getenv("STORAGE_DIR", "./data/sessions")
    )
    resolved_admins = (
        frozenset(name.strip().lower() for name in admin_usernames if name and name.strip())
        if admin_usernames is not None
        else _parse_admin_usernames(os.getenv("ADMIN_USERNAMES", ""))
    )
    return PersistenceConfig(
        database_url=normalize_database_url(raw_db),
        storage_dir=_resolve_backend_path(raw_storage),
        session_retention_hours=_get_int_env("SESSION_RETENTION_HOURS", 24, minimum=1),
        auth_token_ttl_hours=_get_int_env("AUTH_TOKEN_TTL_HOURS", 24, minimum=1),
        admin_usernames=resolved_admins,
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


@dataclass(frozen=True)
class SecurityConfig:
    """Rate limiting, HTTP security header, cookie, proxy, and retention sweeper configuration."""

    rate_limit_enabled: bool = True
    rate_limit_auth_per_min: int = 10
    rate_limit_upload_per_hour: int = 20
    rate_limit_chat_per_min: int = 15
    rate_limit_export_per_min: int = 10
    enable_hsts: bool = False
    cookie_secure: bool = False
    trust_proxy_headers: bool = False
    retention_sweep_interval_minutes: int = 60


def get_security_config() -> SecurityConfig:
    """Build SecurityConfig from environment variables with safe defaults."""
    return SecurityConfig(
        rate_limit_enabled=_get_bool_env("RATE_LIMIT_ENABLED", True),
        rate_limit_auth_per_min=_get_int_env("RATE_LIMIT_AUTH_PER_MIN", 10, minimum=1),
        rate_limit_upload_per_hour=_get_int_env("RATE_LIMIT_UPLOAD_PER_HOUR", 20, minimum=1),
        rate_limit_chat_per_min=_get_int_env("RATE_LIMIT_CHAT_PER_MIN", 15, minimum=1),
        rate_limit_export_per_min=_get_int_env("RATE_LIMIT_EXPORT_PER_MIN", 10, minimum=1),
        enable_hsts=_get_bool_env("ENABLE_HSTS", False),
        cookie_secure=_get_bool_env("COOKIE_SECURE", False),
        trust_proxy_headers=_get_bool_env("TRUST_PROXY_HEADERS", False),
        retention_sweep_interval_minutes=_get_int_env(
            "RETENTION_SWEEP_INTERVAL_MINUTES", 60, minimum=1
        ),
    )

