"""Deterministic dataset profiling (overview) without mutating the DataFrame."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from app.analytics.serialization import sanitize_for_json, sanitize_scalar

MAX_PREVIEW_ROWS = 5
MAX_CELL_PREVIEW_LEN = 120
MAX_SAMPLE_VALUES = 3


def _is_true_numeric(series: pd.Series) -> bool:
    """Return True for numeric columns excluding booleans."""
    return bool(
        pd.api.types.is_numeric_dtype(series)
        and not pd.api.types.is_bool_dtype(series)
    )


def _truncate_preview_value(value: Any, max_len: int = MAX_CELL_PREVIEW_LEN) -> Any:
    sanitized = sanitize_scalar(value)
    if isinstance(sanitized, str) and len(sanitized) > max_len:
        return sanitized[: max_len - 3] + "..."
    return sanitized


def build_dataset_overview(df: pd.DataFrame) -> dict[str, Any]:
    """Build a JSON-serializable overview of a DataFrame (FR-02).

    Never mutates the input DataFrame in place.
    """
    row_count = int(len(df))
    column_count = int(len(df.columns))
    columns = [str(col) for col in df.columns]
    dtypes: dict[str, str] = {}
    null_counts: dict[str, int] = {}
    numeric_columns: list[str] = []
    categorical_columns: list[str] = []
    column_details: list[dict[str, Any]] = []
    warnings: list[str] = []

    total_missing = 0

    for col in df.columns:
        col_name = str(col)
        series = df[col]
        dtype_str = str(series.dtype)
        dtypes[col_name] = dtype_str
        null_count = int(series.isna().sum())
        non_null_count = max(0, row_count - null_count)
        null_pct = round((null_count / row_count) * 100.0, 1) if row_count > 0 else 0.0
        null_counts[col_name] = null_count
        total_missing += null_count

        try:
            unique_count = int(series.nunique(dropna=True))
        except TypeError:
            unique_count = int(series.dropna().astype(str).nunique())

        if null_count == row_count and row_count > 0:
            warnings.append(f"Column '{col_name}' contains only missing values.")

        detail: dict[str, Any] = {
            "name": col_name,
            "dtype": dtype_str,
            "role": "categorical",
            "non_null_count": non_null_count,
            "null_count": null_count,
            "null_pct": null_pct,
            "unique_count": unique_count,
            "min": None,
            "max": None,
            "mean": None,
            "median": None,
            "top_value": None,
            "top_count": None,
            "sample_values": [],
        }

        if _is_true_numeric(series):
            numeric_columns.append(col_name)
            detail["role"] = "numeric"
            try:
                non_null_float = series.dropna().astype("float64")
                arr = non_null_float.to_numpy()
                finite_mask = np.isfinite(arr)
                non_finite = int((~finite_mask).sum())
                if non_finite > 0:
                    warnings.append(
                        f"Column '{col_name}' contains {non_finite} non-finite (inf/-inf) value(s)."
                    )
                finite_vals = non_null_float[finite_mask]
                if len(finite_vals) > 0:
                    detail["min"] = float(finite_vals.min())
                    detail["max"] = float(finite_vals.max())
                    detail["mean"] = float(finite_vals.mean())
                    detail["median"] = float(finite_vals.median())
            except (TypeError, ValueError):
                pass
        else:
            categorical_columns.append(col_name)
            non_null = series.dropna()
            if pd.api.types.is_object_dtype(series) and len(non_null) > 0:
                python_types = {type(v).__name__ for v in non_null}
                if len(python_types) > 1:
                    warnings.append(
                        f"Column '{col_name}' has mixed value types: "
                        f"{', '.join(sorted(python_types))}."
                    )
            if len(non_null) > 0:
                try:
                    vc = non_null.value_counts(dropna=True)
                    if len(vc) > 0:
                        detail["top_value"] = _truncate_preview_value(vc.index[0], max_len=48)
                        detail["top_count"] = int(vc.iloc[0])
                        detail["sample_values"] = [
                            _truncate_preview_value(v, max_len=36)
                            for v in vc.index[:MAX_SAMPLE_VALUES]
                        ]
                except TypeError:
                    pass

        column_details.append(detail)

    duplicate_row_count = int(df.duplicated().sum())
    total_cells = row_count * column_count
    completeness_pct = (
        round(((total_cells - total_missing) / total_cells) * 100.0, 1)
        if total_cells > 0
        else 100.0
    )
    try:
        memory_usage_bytes = int(df.memory_usage(deep=False).sum())
    except Exception:
        memory_usage_bytes = 0

    preview_df = df.head(MAX_PREVIEW_ROWS)
    sample_rows: list[dict[str, Any]] = [
        {str(col): _truncate_preview_value(row[col]) for col in df.columns}
        for _, row in preview_df.iterrows()
    ]

    overview: dict[str, Any] = {
        "row_count": row_count,
        "column_count": column_count,
        "columns": columns,
        "dtypes": dtypes,
        "null_counts": null_counts,
        "duplicate_row_count": duplicate_row_count,
        "numeric_columns": numeric_columns,
        "categorical_columns": categorical_columns,
        "warnings": warnings,
        "completeness_pct": completeness_pct,
        "memory_usage_bytes": memory_usage_bytes,
        "column_details": column_details,
        "sample_rows": sample_rows,
    }
    return sanitize_for_json(overview)
