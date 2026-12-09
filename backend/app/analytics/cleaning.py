"""Deterministic data-quality diagnostics and safe cleaning operations (FR-08).

All functions are pure and read-only with respect to the caller's DataFrame:
every cleaning transformation executes on ``df.copy(deep=True)`` and returns
strict JSON-serializable summaries via ``sanitize_for_json()``.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

from app.analytics.exceptions import ToolValidationError
from app.analytics.profiling import _is_true_numeric
from app.analytics.serialization import sanitize_for_json

ALLOWED_CLEANING_OPS: frozenset[str] = frozenset(
    {
        "drop_duplicates",
        "drop_missing_rows",
        "fill_missing",
        "trim_whitespace",
        "cap_outliers_iqr",
    }
)

ALLOWED_FILL_STRATEGIES: frozenset[str] = frozenset(
    {
        "mean",
        "median",
        "mode",
        "constant",
    }
)


def _is_text_series(series: pd.Series) -> bool:
    """Return True for object or string-typed columns."""
    return bool(
        pd.api.types.is_object_dtype(series)
        or pd.api.types.is_string_dtype(series)
    )


def _is_numeric_like_str(value: str) -> bool:
    """Return True if a non-empty string parses as a finite float."""
    stripped = value.strip()
    if not stripped:
        return False
    try:
        parsed = float(stripped)
    except ValueError:
        return False
    return math.isfinite(parsed)


def _extract_finite_numeric(series: pd.Series) -> pd.Series:
    """Return non-null finite float64 values from a numeric Series."""
    numeric = pd.to_numeric(series, errors="coerce").astype("float64")
    return numeric[np.isfinite(numeric)]


def _normalize_optional_str(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped if stripped else None


def _validate_column_exists(df: pd.DataFrame, column: str | None, *, required: bool) -> str | None:
    col = _normalize_optional_str(column)
    if col is None:
        if required:
            raise ToolValidationError("A target 'column' is required for this cleaning operation.")
        return None
    if col not in df.columns:
        raise ToolValidationError(f"Column '{col}' does not exist in the dataset.")
    return col


def diagnose_dataset(df: pd.DataFrame) -> dict[str, Any]:
    """Run deterministic data-quality diagnostics without mutating ``df``.

    Returns a JSON-serializable dict with:
    - ``missing_values``: ``[{column, null_count, null_percentage}]``
    - ``duplicate_row_count``: ``int``
    - ``outliers``: ``[{column, outlier_count, lower_bound, upper_bound}]``
    - ``inconsistent_types``: ``[{column, details}]``
    """
    row_count = int(len(df))
    missing_values: list[dict[str, Any]] = []
    outliers: list[dict[str, Any]] = []
    inconsistent_types: list[dict[str, Any]] = []

    for col in df.columns:
        col_name = str(col)
        series = df[col]

        # 1. Missing values
        null_count = int(series.isna().sum())
        if null_count > 0:
            null_pct = round((null_count / row_count) * 100.0, 2) if row_count > 0 else 0.0
            missing_values.append(
                {
                    "column": col_name,
                    "null_count": null_count,
                    "null_percentage": null_pct,
                }
            )

        # 2. Numeric IQR outliers
        if _is_true_numeric(series):
            finite_vals = _extract_finite_numeric(series)
            if len(finite_vals) >= 4:
                q1 = float(finite_vals.quantile(0.25))
                q3 = float(finite_vals.quantile(0.75))
                iqr = q3 - q1
                if iqr > 0.0:
                    lower_bound = q1 - 1.5 * iqr
                    upper_bound = q3 + 1.5 * iqr
                    outlier_count = int(((finite_vals < lower_bound) | (finite_vals > upper_bound)).sum())
                    if outlier_count > 0:
                        outliers.append(
                            {
                                "column": col_name,
                                "outlier_count": outlier_count,
                                "lower_bound": round(lower_bound, 4),
                                "upper_bound": round(upper_bound, 4),
                            }
                        )
        # 3. Inconsistent types in object/string columns
        elif _is_text_series(series):
            non_null = series.dropna()
            if len(non_null) > 0:
                python_types = {type(v).__name__ for v in non_null}
                if len(python_types) > 1:
                    inconsistent_types.append(
                        {
                            "column": col_name,
                            "details": f"Mixed Python types detected: {', '.join(sorted(python_types))}.",
                        }
                    )
                else:
                    # Check for numeric-like strings mixed with non-numeric strings
                    str_values = [v for v in non_null if isinstance(v, str)]
                    if len(str_values) > 1:
                        numeric_like = sum(1 for v in str_values if _is_numeric_like_str(v))
                        non_numeric = len(str_values) - numeric_like
                        if numeric_like > 0 and non_numeric > 0:
                            inconsistent_types.append(
                                {
                                    "column": col_name,
                                    "details": (
                                        f"Contains {numeric_like} numeric-like string(s) "
                                        f"mixed with {non_numeric} non-numeric string(s)."
                                    ),
                                }
                            )

    duplicate_row_count = int(df.duplicated().sum())

    report: dict[str, Any] = {
        "missing_values": missing_values,
        "duplicate_row_count": duplicate_row_count,
        "outliers": outliers,
        "inconsistent_types": inconsistent_types,
    }
    return sanitize_for_json(report)


def _coerce_constant_fill_value(series: pd.Series, fill_value: Any, column: str) -> Any:
    """Validate and coerce a constant fill value for the target column dtype."""
    if fill_value is None:
        raise ToolValidationError("Strategy 'constant' requires a non-null 'fill_value'.")

    if _is_true_numeric(series):
        if isinstance(fill_value, bool):
            raise ToolValidationError(
                f"Boolean fill_value is not valid for numeric column '{column}'."
            )
        try:
            numeric_val = float(fill_value)
        except (TypeError, ValueError) as exc:
            raise ToolValidationError(
                f"Constant fill_value '{fill_value}' is not valid for numeric column '{column}'."
            ) from exc
        if not math.isfinite(numeric_val):
            raise ToolValidationError(
                f"Constant fill_value for numeric column '{column}' must be finite."
            )
        return numeric_val

    if pd.api.types.is_bool_dtype(series):
        if isinstance(fill_value, bool):
            return fill_value
        if isinstance(fill_value, str):
            lowered = fill_value.strip().lower()
            if lowered == "true":
                return True
            if lowered == "false":
                return False
        raise ToolValidationError(
            f"Constant fill_value '{fill_value}' is not valid for boolean column '{column}'."
        )

    return fill_value


def apply_cleaning(
    df: pd.DataFrame,
    operation: str,
    column: str | None = None,
    strategy: str | None = None,
    fill_value: Any = None,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Execute an allowlisted cleaning operation on a deep copy of ``df``.

    Never mutates the input DataFrame. Returns ``(cleaned_df, summary_dict)``.
    """
    op = _normalize_optional_str(operation)
    if op is None or op not in ALLOWED_CLEANING_OPS:
        allowed_list = ", ".join(sorted(ALLOWED_CLEANING_OPS))
        raise ToolValidationError(
            f"Unsupported cleaning operation '{operation}'. Allowed operations: {allowed_list}."
        )

    work = df.copy(deep=True)
    before_row_count = int(len(work))
    before_null_total = int(work.isna().sum().sum())
    before_duplicate_rows = int(work.duplicated().sum())

    warnings: list[str] = []
    rows_affected = 0
    cells_affected = 0
    description = ""

    if op == "drop_duplicates":
        cleaned = work.drop_duplicates().reset_index(drop=True)
        rows_affected = before_row_count - int(len(cleaned))
        cells_affected = 0
        description = "Drop exact duplicate rows"
        if rows_affected == 0:
            warnings.append("No exact duplicate rows found; dataset will remain unchanged.")

    elif op == "drop_missing_rows":
        col = _validate_column_exists(work, column, required=False)
        if col is not None:
            cleaned = work.dropna(subset=[col]).reset_index(drop=True)
            description = f"Drop rows with missing values in '{col}'"
        else:
            cleaned = work.dropna().reset_index(drop=True)
            description = "Drop rows with missing values in any column"
        rows_affected = before_row_count - int(len(cleaned))
        cells_affected = 0
        if rows_affected == 0:
            warnings.append("No rows with missing values matched; dataset will remain unchanged.")
        elif int(len(cleaned)) == 0 and before_row_count > 0:
            warnings.append("This operation removes all rows from the dataset.")

    elif op == "fill_missing":
        col = _validate_column_exists(work, column, required=True)
        assert col is not None
        strat = _normalize_optional_str(strategy)
        if strat is None or strat not in ALLOWED_FILL_STRATEGIES:
            allowed_strat = ", ".join(sorted(ALLOWED_FILL_STRATEGIES))
            raise ToolValidationError(
                f"Invalid fill strategy '{strategy}'. Allowed strategies: {allowed_strat}."
            )

        series = work[col]
        null_mask = series.isna()
        null_count = int(null_mask.sum())

        if strat in ("mean", "median"):
            if not _is_true_numeric(series):
                raise ToolValidationError(
                    f"Strategy '{strat}' requires a numeric column, but '{col}' is not numeric."
                )
            finite_vals = _extract_finite_numeric(series)
            if len(finite_vals) == 0:
                raise ToolValidationError(
                    f"Cannot compute {strat} for '{col}' because it has no valid numeric values."
                )
            computed = float(finite_vals.mean() if strat == "mean" else finite_vals.median())
            if not math.isfinite(computed):
                raise ToolValidationError(
                    f"Computed {strat} for '{col}' is not finite."
                )
            resolved_fill: Any = computed
            description = f"Fill missing values in '{col}' with {strat} ({round(computed, 4)})"

        elif strat == "mode":
            modes = series.dropna().mode()
            if modes.empty:
                raise ToolValidationError(
                    f"Cannot compute mode for '{col}' because it has no non-null values."
                )
            resolved_fill = modes.iloc[0]
            description = f"Fill missing values in '{col}' with mode ({resolved_fill})"

        else:  # constant
            resolved_fill = _coerce_constant_fill_value(series, fill_value, col)
            description = f"Fill missing values in '{col}' with constant ({resolved_fill})"

        cleaned = work
        if null_count > 0:
            try:
                cleaned[col] = cleaned[col].fillna(resolved_fill)
            except (TypeError, ValueError):
                # e.g., nullable integer column filled with a non-integer float mean
                cleaned[col] = cleaned[col].astype("float64").fillna(resolved_fill)
        else:
            warnings.append(f"Column '{col}' has no missing values; dataset will remain unchanged.")

        rows_affected = null_count
        cells_affected = null_count

    elif op == "trim_whitespace":
        col = _validate_column_exists(work, column, required=False)
        if col is not None:
            if not _is_text_series(work[col]):
                raise ToolValidationError(
                    f"Column '{col}' is not a text column and cannot have whitespace trimmed."
                )
            target_cols = [col]
            description = f"Trim leading/trailing whitespace in '{col}'"
        else:
            target_cols = [str(c) for c in work.columns if _is_text_series(work[c])]
            description = "Trim leading/trailing whitespace in all text columns"
            if not target_cols:
                warnings.append("No text columns found to trim whitespace.")

        cleaned = work
        changed_rows_mask = pd.Series(False, index=cleaned.index, dtype=bool)
        for target_col in target_cols:
            series = cleaned[target_col]
            str_mask = series.map(lambda v: isinstance(v, str))
            if not bool(str_mask.any()):
                continue
            orig_strs = series[str_mask]
            trimmed_strs = orig_strs.str.strip()
            diff_mask = orig_strs != trimmed_strs
            col_changes = int(diff_mask.sum())
            if col_changes > 0:
                cleaned.loc[diff_mask[diff_mask].index, target_col] = trimmed_strs[diff_mask]
                cells_affected += col_changes
                changed_rows_mask.loc[diff_mask[diff_mask].index] = True

        rows_affected = int(changed_rows_mask.sum())
        if cells_affected == 0 and target_cols:
            warnings.append("No leading or trailing whitespace found; dataset will remain unchanged.")

    else:  # cap_outliers_iqr
        col = _validate_column_exists(work, column, required=True)
        assert col is not None
        series = work[col]
        if not _is_true_numeric(series):
            raise ToolValidationError(
                f"Column '{col}' must be numeric to cap outliers using the IQR method."
            )

        finite_vals = _extract_finite_numeric(series)
        if len(finite_vals) < 4:
            raise ToolValidationError(
                f"Column '{col}' requires at least 4 finite numeric values to compute IQR bounds."
            )

        q1 = float(finite_vals.quantile(0.25))
        q3 = float(finite_vals.quantile(0.75))
        iqr = q3 - q1

        cleaned = work
        if iqr <= 0.0:
            description = f"Cap IQR outliers in '{col}'"
            warnings.append(f"IQR is 0 for column '{col}'; no outliers can be capped.")
        else:
            lower_bound = q1 - 1.5 * iqr
            upper_bound = q3 + 1.5 * iqr
            description = (
                f"Cap IQR outliers in '{col}' to "
                f"[{round(lower_bound, 4)}, {round(upper_bound, 4)}]"
            )
            numeric_full = pd.to_numeric(series, errors="coerce").astype("float64")
            finite_mask = np.isfinite(numeric_full)
            outlier_mask = finite_mask & ((numeric_full < lower_bound) | (numeric_full > upper_bound))
            outlier_count = int(outlier_mask.sum())

            if outlier_count > 0:
                clipped = numeric_full.copy()
                clipped.loc[outlier_mask] = clipped.loc[outlier_mask].clip(
                    lower=lower_bound, upper=upper_bound
                )
                # Preserve original column values where not outlier (including NaNs)
                if pd.api.types.is_integer_dtype(series) and (
                    not lower_bound.is_integer() or not upper_bound.is_integer()
                ):
                    cleaned[col] = series.astype("float64")
                cleaned.loc[outlier_mask, col] = clipped.loc[outlier_mask]
            else:
                warnings.append(
                    f"No IQR outliers detected in '{col}'; dataset will remain unchanged."
                )

            rows_affected = outlier_count
            cells_affected = outlier_count

    after_row_count = int(len(cleaned))
    after_null_total = int(cleaned.isna().sum().sum())
    after_duplicate_rows = int(cleaned.duplicated().sum())

    summary: dict[str, Any] = {
        "operation": op,
        "description": description,
        "before_row_count": before_row_count,
        "after_row_count": after_row_count,
        "rows_affected": rows_affected,
        "cells_affected": cells_affected,
        "before_null_total": before_null_total,
        "after_null_total": after_null_total,
        "before_duplicate_rows": before_duplicate_rows,
        "after_duplicate_rows": after_duplicate_rows,
        "warnings": warnings,
    }
    return cleaned, sanitize_for_json(summary)


def preview_cleaning(
    df: pd.DataFrame,
    operation: str,
    column: str | None = None,
    strategy: str | None = None,
    fill_value: Any = None,
) -> dict[str, Any]:
    """Preview an allowlisted cleaning operation without mutating ``df``."""
    _cleaned, summary = apply_cleaning(
        df=df,
        operation=operation,
        column=column,
        strategy=strategy,
        fill_value=fill_value,
    )
    return summary
