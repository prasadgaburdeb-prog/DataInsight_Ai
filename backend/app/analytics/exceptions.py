"""Structured exception hierarchy for deterministic analytics and loading."""

from __future__ import annotations


class AnalyticsError(Exception):
    """Base class for controlled analytics engine errors."""

    error_code: str = "ANALYTICS_ERROR"

    def __init__(self, message: str, *, error_code: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        if error_code is not None:
            self.error_code = error_code


class UnsupportedFileError(AnalyticsError):
    """Raised when an uploaded file has an unsupported extension."""

    error_code = "UNSUPPORTED_FILE"


class FileTooLargeError(AnalyticsError):
    """Raised when an uploaded file exceeds the configured byte limit."""

    error_code = "FILE_TOO_LARGE"


class MalformedFileError(AnalyticsError):
    """Raised when a file is empty, corrupted, binary-masquerading, or unparseable."""

    error_code = "MALFORMED_FILE"


class DuplicateHeaderError(MalformedFileError):
    """Raised when a dataset contains duplicate column headers."""

    error_code = "DUPLICATE_HEADERS"


class DatasetLimitError(AnalyticsError):
    """Raised when a dataset exceeds configured row or column limits."""

    error_code = "DATASET_LIMIT_EXCEEDED"


class ToolValidationError(AnalyticsError):
    """Raised when an analytics tool receives invalid column or parameter arguments."""

    error_code = "TOOL_VALIDATION_ERROR"
