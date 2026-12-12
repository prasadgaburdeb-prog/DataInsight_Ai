"""Allowlisted deterministic Pandas analytics tools (FR-03).

All functions treat the input DataFrame as strictly read-only and return
JSON-serializable dictionaries with no NaN, NaT, or non-finite values.
"""

from __future__ import annotations

import re
from typing import Any

import numpy as np
import pandas as pd

from app.analytics.exceptions import ToolValidationError
from app.analytics.profiling import build_dataset_overview
from app.analytics.serialization import sanitize_for_json, sanitize_scalar

MAX_TOP_N = 100


_SMART_PUNCT_TABLE = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "-",
        "\u2014": "-",
        "\u00a0": " ",
    }
)


def _normalize_column_key(name: str) -> str:
    """Normalize whitespace, smart punctuation, and case for unambiguous lookup."""
    normalized = name.translate(_SMART_PUNCT_TABLE)
    normalized = re.sub(r"\s+", " ", normalized).strip().lower()
    return normalized


def resolve_column_name(df: pd.DataFrame, column: str, role: str = "column") -> str:
    """Resolve a requested column name deterministically.

    1. Exact match against ``df.columns``.
    2. Unambiguous normalized match (collapsed whitespace/newlines, smart quotes, case).
    3. Raises ``ToolValidationError`` if missing or ambiguous (never guesses).
    """
    if not isinstance(column, str) or not column.strip():
        raise ToolValidationError(f"A non-empty {role} name must be provided.")
    if column in df.columns:
        return column

    target = _normalize_column_key(column)
    matches = [col for col in df.columns if _normalize_column_key(str(col)) == target]
    if len(matches) == 1:
        return str(matches[0])

    available = ", ".join(str(c) for c in df.columns)
    if len(matches) > 1:
        matched_str = ", ".join(str(c) for c in matches)
        raise ToolValidationError(
            f"Column '{column}' is ambiguous and matched multiple columns: {matched_str}. "
            f"Use an exact column name from: {available}."
        )
    raise ToolValidationError(
        f"Column '{column}' does not exist in the dataset. Available columns: {available}."
    )


def _validate_numeric_column(df: pd.DataFrame, column: str) -> str:
    resolved = resolve_column_name(df, column)
    series = df[resolved]
    if pd.api.types.is_bool_dtype(series) or not pd.api.types.is_numeric_dtype(series):
        raise ToolValidationError(
            f"Column '{resolved}' has dtype '{series.dtype}' and is not numeric."
        )
    return resolved


def _validate_top_n(top_n: int) -> int:
    if isinstance(top_n, bool) or not isinstance(top_n, int):
        raise ToolValidationError("Parameter 'top_n' must be an integer.")
    if top_n < 1 or top_n > MAX_TOP_N:
        raise ToolValidationError(
            f"Parameter 'top_n' must be between 1 and {MAX_TOP_N}."
        )
    return top_n


def get_dataset_overview(df: pd.DataFrame) -> dict[str, Any]:
    """Return the deterministic overview of the dataset."""
    return build_dataset_overview(df)


def get_numeric_summary(df: pd.DataFrame, column: str) -> dict[str, Any]:
    """Compute count, mean, median, min, max, and std for a numeric column (FR-03).

    Excludes missing (NaN) and non-finite (inf/-inf) values from calculations
    and reports their counts explicitly. Never mutates the input DataFrame.
    """
    column = _validate_numeric_column(df, column)

    series = df[column]
    total_rows = int(len(series))
    null_count = int(series.isna().sum())

    # Convert non-null values to float64 on a copy to detect inf/-inf cleanly
    non_null = series.dropna().astype("float64")
    finite_mask = np.isfinite(non_null.to_numpy())
    non_finite_count = int((~finite_mask).sum())
    finite_values = non_null[finite_mask]
    count = int(len(finite_values))

    if count == 0:
        result: dict[str, Any] = {
            "column": column,
            "total_rows": total_rows,
            "count": 0,
            "null_count": null_count,
            "non_finite_count": non_finite_count,
            "mean": None,
            "median": None,
            "min": None,
            "max": None,
            "std": None,
            "note": "No finite numeric values are available to compute summary statistics.",
        }
        return sanitize_for_json(result)

    std_val = float(finite_values.std(ddof=1)) if count >= 2 else None

    result = {
        "column": column,
        "total_rows": total_rows,
        "count": count,
        "null_count": null_count,
        "non_finite_count": non_finite_count,
        "mean": float(finite_values.mean()),
        "median": float(finite_values.median()),
        "min": float(finite_values.min()),
        "max": float(finite_values.max()),
        "std": std_val,
    }
    return sanitize_for_json(result)


def get_category_frequencies(
    df: pd.DataFrame,
    column: str,
    top_n: int = 10,
) -> dict[str, Any]:
    """Compute top category frequencies for a selected column (FR-03).

    Uses deterministic tie-breaking: descending count, then ascending string
    representation of the category value. Never mutates the input DataFrame.
    """
    column = resolve_column_name(df, column)
    limit = _validate_top_n(top_n)

    series = df[column]
    total_rows = int(len(series))
    null_count = int(series.isna().sum())
    non_null = series.dropna()
    non_null_count = int(len(non_null))

    if non_null_count == 0:
        return sanitize_for_json(
            {
                "column": column,
                "top_n": limit,
                "total_rows": total_rows,
                "non_null_count": 0,
                "null_count": null_count,
                "unique_count": 0,
                "has_ties_at_cutoff": False,
                "frequencies": [],
            }
        )

    raw_counts = non_null.value_counts(dropna=True)
    # Deterministic sort: (-count, str(sanitized_value))
    items: list[tuple[Any, int]] = [
        (sanitize_scalar(val), int(cnt)) for val, cnt in raw_counts.items()
    ]
    items.sort(key=lambda pair: (-pair[1], str(pair[0])))

    unique_count = len(items)
    selected = items[:limit]
    has_ties_at_cutoff = bool(
        unique_count > limit and items[limit - 1][1] == items[limit][1]
    )

    frequencies = [
        {
            "value": val,
            "count": cnt,
            "percentage": round((cnt / non_null_count) * 100.0, 2),
        }
        for val, cnt in selected
    ]

    return sanitize_for_json(
        {
            "column": column,
            "top_n": limit,
            "total_rows": total_rows,
            "non_null_count": non_null_count,
            "null_count": null_count,
            "unique_count": unique_count,
            "has_ties_at_cutoff": has_ties_at_cutoff,
            "frequencies": frequencies,
        }
    )


def get_grouped_sum(
    df: pd.DataFrame,
    group_by_column: str,
    value_column: str,
    top_n: int = 20,
) -> dict[str, Any]:
    """Compute grouped sums of a numeric column by a grouping column (FR-03).

    Excludes rows with null grouping keys, null values, or non-finite values
    and reports those counts explicitly. Uses deterministic tie-breaking:
    descending sum, then ascending string representation of the group key.
    Never mutates the input DataFrame.
    """
    group_by_column = resolve_column_name(df, group_by_column, role="group_by_column")
    value_column = _validate_numeric_column(df, value_column)
    limit = _validate_top_n(top_n)

    work = pd.DataFrame(
        {
            "__group__": df[group_by_column].copy(),
            "__value__": df[value_column].copy(),
        }
    )

    null_group_mask = work["__group__"].isna()
    excluded_null_group_rows = int(null_group_mask.sum())
    work = work.loc[~null_group_mask].copy()

    null_value_mask = work["__value__"].isna()
    excluded_null_value_rows = int(null_value_mask.sum())
    work = work.loc[~null_value_mask].copy()

    if len(work) > 0:
        numeric_vals = work["__value__"].astype("float64")
        finite_mask = np.isfinite(numeric_vals.to_numpy())
        excluded_non_finite_rows = int((~finite_mask).sum())
        work = work.loc[finite_mask].copy()
        work["__value__"] = numeric_vals.loc[finite_mask]
    else:
        excluded_non_finite_rows = 0

    if len(work) == 0:
        return sanitize_for_json(
            {
                "group_by_column": group_by_column,
                "value_column": value_column,
                "top_n": limit,
                "total_groups": 0,
                "excluded_null_group_rows": excluded_null_group_rows,
                "excluded_null_value_rows": excluded_null_value_rows,
                "excluded_non_finite_rows": excluded_non_finite_rows,
                "grand_total": 0.0,
                "has_ties_at_cutoff": False,
                "groups": [],
            }
        )

    grouped = (
        work.groupby("__group__", dropna=True)["__value__"]
        .agg(total="sum", row_count="count")
        .reset_index()
    )

    records: list[tuple[Any, float, int]] = [
        (
            sanitize_scalar(row["__group__"]),
            float(row["total"]),
            int(row["row_count"]),
        )
        for _, row in grouped.iterrows()
    ]
    # Deterministic sort: (-sum, str(group))
    records.sort(key=lambda item: (-item[1], str(item[0])))

    total_groups = len(records)
    grand_total = float(sum(item[1] for item in records))
    selected = records[:limit]
    has_ties_at_cutoff = bool(
        total_groups > limit and records[limit - 1][1] == records[limit][1]
    )

    groups_output = [
        {
            "group": grp,
            "sum": total,
            "row_count": cnt,
        }
        for grp, total, cnt in selected
    ]

    return sanitize_for_json(
        {
            "group_by_column": group_by_column,
            "value_column": value_column,
            "top_n": limit,
            "total_groups": total_groups,
            "excluded_null_group_rows": excluded_null_group_rows,
            "excluded_null_value_rows": excluded_null_value_rows,
            "excluded_non_finite_rows": excluded_non_finite_rows,
            "grand_total": grand_total,
            "has_ties_at_cutoff": has_ties_at_cutoff,
            "groups": groups_output,
        }
    )
