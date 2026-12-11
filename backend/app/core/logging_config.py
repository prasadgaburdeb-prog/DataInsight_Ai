"""Log redaction filter to prevent secrets and tokens from leaking into logs."""

from __future__ import annotations

import logging
import os
import re

REDACTED = "***REDACTED***"

_PLACEHOLDER_PREFIXES = ("your_", "replace_", "changeme")

_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Authorization Bearer tokens
    (re.compile(r"(?i)\b(Bearer\s+)[^\s\"',;}\]]+"), rf"\1{REDACTED}"),
    # Google API keys (e.g. AIza...)
    (re.compile(r"\bAIza[0-9A-Za-z\-_]{8,}\b"), REDACTED),
    # GEMINI_API_KEY=... or "GEMINI_API_KEY": "..."
    (
        re.compile(r"(?i)(GEMINI_API_KEY\s*['\"]?\s*[:=]\s*['\"]?)([^\s\"',;}\]]+)"),
        rf"\1{REDACTED}",
    ),
    # password=... or "password": "..."
    (
        re.compile(r"(?i)(\bpassword\s*['\"]?\s*[:=]\s*['\"]?)([^\s\"',;}\]]+)"),
        rf"\1{REDACTED}",
    ),
    # access_token=... or "access_token": "..."
    (
        re.compile(r"(?i)(\baccess_token\s*['\"]?\s*[:=]\s*['\"]?)([^\s\"',;}\]]+)"),
        rf"\1{REDACTED}",
    ),
)

_TARGET_LOGGERS = (
    "",
    "uvicorn",
    "uvicorn.access",
    "uvicorn.error",
    "fastapi",
)


def redact_sensitive_text(text: str) -> str:
    """Scrub Bearer tokens, API keys, passwords, and live GEMINI_API_KEY values."""
    if not text:
        return text

    sanitized = text
    live_gemini_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    if (
        len(live_gemini_key) >= 4
        and not any(live_gemini_key.lower().startswith(p) for p in _PLACEHOLDER_PREFIXES)
        and live_gemini_key in sanitized
    ):
        sanitized = sanitized.replace(live_gemini_key, REDACTED)

    for pattern, replacement in _PATTERNS:
        sanitized = pattern.sub(replacement, sanitized)

    return sanitized


class SecretRedactingFilter(logging.Filter):
    """Logging filter that redacts sensitive credentials from log records."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            if isinstance(record.msg, str):
                if record.args:
                    try:
                        formatted = record.getMessage()
                    except Exception:
                        formatted = f"{record.msg} {record.args}"
                    record.msg = redact_sensitive_text(formatted)
                    record.args = None
                else:
                    record.msg = redact_sensitive_text(record.msg)
            elif record.msg is not None:
                record.msg = redact_sensitive_text(str(record.msg))
                record.args = None

            if record.exc_text:
                record.exc_text = redact_sensitive_text(record.exc_text)
        except Exception:
            # Never break logging if redaction encounters an unexpected record shape.
            pass
        return True


def _attach_filter_idempotent(target: logging.Logger | logging.Handler, filt: SecretRedactingFilter) -> None:
    if not any(isinstance(existing, SecretRedactingFilter) for existing in target.filters):
        target.addFilter(filt)


def install_log_redaction() -> None:
    """Idempotently attach SecretRedactingFilter to root and ASGI server loggers."""
    filt = SecretRedactingFilter()
    for logger_name in _TARGET_LOGGERS:
        target_logger = logging.getLogger(logger_name)
        _attach_filter_idempotent(target_logger, filt)
        for handler in target_logger.handlers:
            _attach_filter_idempotent(handler, filt)
