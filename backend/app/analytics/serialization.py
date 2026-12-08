"""JSON-safe value sanitization for deterministic analytics outputs.

Ensures no NaN, NaT, Infinity, -Infinity, NumPy scalars, or unsupported dtypes
leak into tool or profiling outputs.
"""

from __future__ import annotations

import datetime
import decimal
import math
from typing import Any

import numpy as np
import pandas as pd


def _is_missing(value: Any) -> bool:
    """Return True if value represents a Pandas/NumPy missing value (NaN/NaT/NA)."""
    if value is None or value is pd.NA or value is pd.NaT:
        return True
    if isinstance(value, (float, np.floating)):
        return math.isnan(float(value))
    try:
        result = pd.isna(value)
        if isinstance(result, (bool, np.bool_)):
            return bool(result)
    except (TypeError, ValueError):
        return False
    return False


def sanitize_scalar(value: Any) -> Any:
    """Convert a single Python/NumPy/Pandas value to a strict JSON-serializable primitive."""
    if _is_missing(value):
        return None

    if isinstance(value, (bool, np.bool_)):
        return bool(value)

    if isinstance(value, (int, np.integer)):
        return int(value)

    if isinstance(value, (float, np.floating)):
        fval = float(value)
        if not math.isfinite(fval):
            return None
        return fval

    if isinstance(value, decimal.Decimal):
        if not value.is_finite():
            return None
        return float(value)

    if isinstance(value, pd.Timestamp):
        if pd.isna(value):
            return None
        return value.isoformat()

    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return value.isoformat()

    if isinstance(value, (pd.Timedelta, datetime.timedelta)):
        return str(value)

    if isinstance(value, np.datetime64):
        ts = pd.Timestamp(value)
        return None if pd.isna(ts) else ts.isoformat()

    if isinstance(value, (bytes, bytearray)):
        return value.decode("utf-8", errors="replace")

    if isinstance(value, str):
        return value

    return str(value)


def sanitize_for_json(obj: Any) -> Any:
    """Recursively sanitize dicts, lists, tuples, and scalars for strict JSON encoding."""
    if isinstance(obj, dict):
        return {str(k): sanitize_for_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitize_for_json(item) for item in obj]
    if isinstance(obj, np.ndarray):
        return [sanitize_for_json(item) for item in obj.tolist()]
    return sanitize_scalar(obj)
