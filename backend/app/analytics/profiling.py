"""Deterministic dataset profiling (overview) without mutating the DataFrame."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from app.analytics.serialization import sanitize_for_json


def _is_true_numeric(series: pd.Series) -> bool:
    """Return True for numeric columns excluding booleans."""
    return bool(
        pd.api.types.is_numeric_dtype(series)
        and not pd.api.types.is_bool_dtype(series)
    )


def build_dataset_overview(df: pd.DataFrame) -> dict[str, Any]:
    """Build a JSON-serializable overview of a DataFrame (FR-02).

    Never mutates the input DataFrame in place.
    """
    columns = [str(col) for col in df.columns]
    dtypes: dict[str, str] = {}
    null_counts: dict[str, int] = {}
    numeric_columns: list[str] = []
    categorical_columns: list[str] = []
    warnings: list[str] = []

    for col in df.columns:
        col_name = str(col)
        series = df[col]
        dtypes[col_name] = str(series.dtype)
        null_count = int(series.isna().sum())
        null_counts[col_name] = null_count

        if null_count == len(df) and len(df) > 0:
            warnings.append(f"Column '{col_name}' contains only missing values.")

        if _is_true_numeric(series):
            numeric_columns.append(col_name)
            try:
                non_finite = int(np.isinf(series.to_numpy(dtype="float64", na_value=np.nan)).sum())
                if non_finite > 0:
                    warnings.append(
                        f"Column '{col_name}' contains {non_finite} non-finite (inf/-inf) value(s)."
                    )
            except (TypeError, ValueError):
                pass
        else:
            categorical_columns.append(col_name)
            if pd.api.types.is_object_dtype(series):
                non_null = series.dropna()
                if len(non_null) > 0:
                    python_types = {type(v).__name__ for v in non_null}
                    if len(python_types) > 1:
                        warnings.append(
                            f"Column '{col_name}' has mixed value types: "
                            f"{', '.join(sorted(python_types))}."
                        )

    duplicate_row_count = int(df.duplicated().sum())

    overview: dict[str, Any] = {
        "row_count": int(len(df)),
        "column_count": int(len(df.columns)),
        "columns": columns,
        "dtypes": dtypes,
        "null_counts": null_counts,
        "duplicate_row_count": duplicate_row_count,
        "numeric_columns": numeric_columns,
        "categorical_columns": categorical_columns,
        "warnings": warnings,
    }
    return sanitize_for_json(overview)
