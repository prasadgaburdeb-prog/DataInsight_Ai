"""Deterministic Plotly chart specification builder (FR-07).

Generates validated, JSON-serializable Plotly figure specs strictly from
read-only Pandas calculations. The LLM never produces raw HTML, JavaScript,
or Plotly JSON.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
import plotly.graph_objects as go

from app.analytics.exceptions import ToolValidationError
from app.analytics.serialization import sanitize_for_json, sanitize_scalar
from app.analytics.tools import (
    MAX_TOP_N,
    get_category_frequencies,
    get_grouped_sum,
)

ALLOWED_CHART_TYPES: frozenset[str] = frozenset({"bar", "line", "scatter", "histogram"})

MAX_LINE_POINTS = 500
MAX_SCATTER_POINTS = 1000
MIN_HIST_BINS = 2
MAX_HIST_BINS = 100
MAX_TITLE_LENGTH = 140


def _clean_text(value: str, max_len: int = MAX_TITLE_LENGTH) -> str:
    """Strip control characters and angle brackets so chart titles stay plain text."""
    cleaned = "".join(ch for ch in value if ch.isprintable()).strip()
    cleaned = cleaned.replace("<", "").replace(">", "")
    return cleaned[:max_len]


def _validate_column_exists(df: pd.DataFrame, column: str, role: str) -> None:
    if not isinstance(column, str) or not column.strip():
        raise ToolValidationError(f"A non-empty {role} must be provided.")
    if column not in df.columns:
        available = ", ".join(str(c) for c in df.columns)
        raise ToolValidationError(
            f"Column '{column}' does not exist in the dataset. Available columns: {available}."
        )


def _validate_numeric_column(df: pd.DataFrame, column: str, role: str) -> None:
    _validate_column_exists(df, column, role)
    series = df[column]
    if pd.api.types.is_bool_dtype(series) or not pd.api.types.is_numeric_dtype(series):
        raise ToolValidationError(
            f"Column '{column}' has dtype '{series.dtype}' and is not numeric."
        )


def _validate_int_range(value: int, name: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ToolValidationError(f"Parameter '{name}' must be an integer.")
    if value < minimum or value > maximum:
        raise ToolValidationError(
            f"Parameter '{name}' must be between {minimum} and {maximum}."
        )
    return value


def _base_layout(title: str, x_title: str, y_title: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    layout: dict[str, Any] = {
        "title": {"text": _clean_text(title)},
        "xaxis": {"title": {"text": _clean_text(x_title)}, "automargin": True},
        "yaxis": {"title": {"text": _clean_text(y_title)}, "automargin": True},
        "margin": {"l": 56, "r": 24, "t": 48, "b": 56},
        "autosize": True,
        "paper_bgcolor": "#ffffff",
        "plot_bgcolor": "#f8fafc",
        "font": {"family": "Inter, Segoe UI, Roboto, sans-serif", "size": 12, "color": "#0f172a"},
    }
    if extra:
        layout.update(extra)
    return layout


def _build_bar_chart(
    df: pd.DataFrame,
    x_column: str,
    y_column: str | None,
    top_n: int,
    title: str | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    notes: list[str] = []

    if y_column:
        agg = get_grouped_sum(df, group_by_column=x_column, value_column=y_column, top_n=top_n)
        groups = agg["groups"]
        if not groups:
            raise ToolValidationError(
                f"No valid grouped values available to plot '{y_column}' by '{x_column}'."
            )
        x_vals = [str(g["group"]) for g in groups]
        y_vals = [g["sum"] for g in groups]
        chart_title = _clean_text(title or f"Total {y_column} by {x_column}")
        y_axis_title = f"Sum of {y_column}"

        if agg["excluded_null_group_rows"] > 0:
            notes.append(f"Excluded {agg['excluded_null_group_rows']} row(s) with missing '{x_column}'.")
        if agg["excluded_null_value_rows"] > 0:
            notes.append(f"Excluded {agg['excluded_null_value_rows']} row(s) with missing '{y_column}'.")
        if agg["excluded_non_finite_rows"] > 0:
            notes.append(f"Excluded {agg['excluded_non_finite_rows']} row(s) with non-finite '{y_column}'.")
        if agg["total_groups"] > len(groups):
            notes.append(f"Showing top {len(groups)} of {agg['total_groups']} groups.")
        if agg["has_ties_at_cutoff"]:
            notes.append("Tie detected at the top-N cutoff (broken alphabetically).")

        metadata = {
            "chart_type": "bar",
            "mode": "grouped_sum",
            "title": chart_title,
            "x_column": x_column,
            "y_column": y_column,
            "bar_count": len(groups),
            "total_groups": agg["total_groups"],
            "grand_total": agg["grand_total"],
            "top_bars": groups[:5],
            "notes": notes,
        }
    else:
        freq = get_category_frequencies(df, column=x_column, top_n=top_n)
        items = freq["frequencies"]
        if not items:
            raise ToolValidationError(
                f"No non-null values available in '{x_column}' to plot category frequencies."
            )
        x_vals = [str(item["value"]) for item in items]
        y_vals = [item["count"] for item in items]
        chart_title = _clean_text(title or f"Top Categories in {x_column}")
        y_axis_title = "Count"

        if freq["null_count"] > 0:
            notes.append(f"Excluded {freq['null_count']} row(s) with missing '{x_column}'.")
        if freq["unique_count"] > len(items):
            notes.append(f"Showing top {len(items)} of {freq['unique_count']} unique categories.")
        if freq["has_ties_at_cutoff"]:
            notes.append("Tie detected at the top-N cutoff (broken alphabetically).")

        metadata = {
            "chart_type": "bar",
            "mode": "category_frequency",
            "title": chart_title,
            "x_column": x_column,
            "y_column": None,
            "bar_count": len(items),
            "unique_count": freq["unique_count"],
            "top_bars": items[:5],
            "notes": notes,
        }

    fig = go.Figure(
        data=[
            go.Bar(
                x=x_vals,
                y=y_vals,
                marker={"color": "#2563eb"},
                name=y_axis_title,
            )
        ],
        layout=_base_layout(chart_title, x_column, y_axis_title),
    )
    fig_dict = fig.to_dict()
    chart_spec = sanitize_for_json(
        {
            "chart_type": "bar",
            "title": chart_title,
            "data": fig_dict["data"],
            "layout": fig_dict["layout"],
            "notes": notes,
        }
    )
    return chart_spec, sanitize_for_json(metadata)


def _build_histogram_chart(
    df: pd.DataFrame,
    x_column: str,
    nbins: int,
    title: str | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    _validate_numeric_column(df, x_column, "x_column")
    valid_bins = _validate_int_range(nbins, "nbins", MIN_HIST_BINS, MAX_HIST_BINS)

    series = df[x_column]
    null_count = int(series.isna().sum())
    non_null = series.dropna().astype("float64")
    finite_mask = np.isfinite(non_null.to_numpy())
    non_finite_count = int((~finite_mask).sum())
    values = non_null.to_numpy()[finite_mask]

    if len(values) == 0:
        raise ToolValidationError(
            f"Column '{x_column}' has no finite numeric values to plot a histogram."
        )

    counts, bin_edges = np.histogram(values, bins=valid_bins)
    centers = [float((bin_edges[i] + bin_edges[i + 1]) / 2.0) for i in range(len(counts))]
    widths = [float(bin_edges[i + 1] - bin_edges[i]) for i in range(len(counts))]
    hover_labels = [
        f"[{bin_edges[i]:.4g}, {bin_edges[i + 1]:.4g}{']' if i == len(counts) - 1 else ')'}"
        for i in range(len(counts))
    ]

    notes: list[str] = []
    if null_count > 0:
        notes.append(f"Excluded {null_count} row(s) with missing '{x_column}'.")
    if non_finite_count > 0:
        notes.append(f"Excluded {non_finite_count} row(s) with non-finite '{x_column}'.")

    chart_title = _clean_text(title or f"Distribution of {x_column}")
    fig = go.Figure(
        data=[
            go.Bar(
                x=centers,
                y=[int(c) for c in counts],
                width=widths,
                customdata=hover_labels,
                hovertemplate="Bin: %{customdata}<br>Count: %{y}<extra></extra>",
                marker={"color": "#2563eb", "line": {"color": "#ffffff", "width": 1}},
                name="Frequency",
            )
        ],
        layout=_base_layout(chart_title, x_column, "Count", extra={"bargap": 0.04}),
    )
    fig_dict = fig.to_dict()
    chart_spec = sanitize_for_json(
        {
            "chart_type": "histogram",
            "title": chart_title,
            "data": fig_dict["data"],
            "layout": fig_dict["layout"],
            "notes": notes,
        }
    )
    metadata = sanitize_for_json(
        {
            "chart_type": "histogram",
            "title": chart_title,
            "x_column": x_column,
            "count": int(len(values)),
            "nbins": valid_bins,
            "min": float(np.min(values)),
            "max": float(np.max(values)),
            "mean": float(np.mean(values)),
            "notes": notes,
        }
    )
    return chart_spec, metadata


def _build_line_chart(
    df: pd.DataFrame,
    x_column: str,
    y_column: str | None,
    title: str | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    _validate_column_exists(df, x_column, "x_column")
    if not y_column:
        raise ToolValidationError("A numeric 'y_column' is required for a line chart.")
    _validate_numeric_column(df, y_column, "y_column")

    work = pd.DataFrame({"__x__": df[x_column].copy(), "__y__": df[y_column].copy()})
    before_rows = len(work)
    work = work.dropna(subset=["__x__", "__y__"]).copy()
    excluded_nulls = before_rows - len(work)

    if len(work) == 0:
        raise ToolValidationError(
            f"No valid pairs of '{x_column}' and '{y_column}' are available for a line chart."
        )

    y_num = work["__y__"].astype("float64")
    finite_mask = np.isfinite(y_num.to_numpy())
    excluded_non_finite = int((~finite_mask).sum())
    work = work.loc[finite_mask].copy()
    work["__y__"] = y_num.loc[finite_mask]

    if len(work) == 0:
        raise ToolValidationError(
            f"No finite numeric values in '{y_column}' are available for a line chart."
        )

    notes: list[str] = []
    if excluded_nulls > 0:
        notes.append(f"Excluded {excluded_nulls} row(s) with missing values.")
    if excluded_non_finite > 0:
        notes.append(f"Excluded {excluded_non_finite} row(s) with non-finite '{y_column}'.")

    # Aggregate duplicate x values deterministically by mean
    has_duplicates = bool(work["__x__"].duplicated().any())
    if has_duplicates:
        grouped = work.groupby("__x__", sort=True, dropna=True)["__y__"].mean().reset_index()
        notes.append(f"Aggregated duplicate '{x_column}' values using the mean of '{y_column}'.")
    else:
        try:
            grouped = work.sort_values(by="__x__", kind="mergesort").reset_index(drop=True)
        except TypeError:
            grouped = work.reset_index(drop=True)

    total_points = len(grouped)
    if total_points > MAX_LINE_POINTS:
        indices = np.linspace(0, total_points - 1, MAX_LINE_POINTS, dtype=int)
        grouped = grouped.iloc[indices].reset_index(drop=True)
        notes.append(
            f"Uniformly sampled {MAX_LINE_POINTS} of {total_points} ordered points for display."
        )

    x_vals = [sanitize_scalar(v) for v in grouped["__x__"].tolist()]
    y_vals = [float(v) for v in grouped["__y__"].tolist()]

    chart_title = _clean_text(title or f"{y_column} over {x_column}")
    y_label = f"Mean of {y_column}" if has_duplicates else y_column
    fig = go.Figure(
        data=[
            go.Scatter(
                x=x_vals,
                y=y_vals,
                mode="lines+markers",
                line={"color": "#2563eb", "width": 2},
                marker={"size": 5, "color": "#1d4ed8"},
                name=y_label,
            )
        ],
        layout=_base_layout(chart_title, x_column, y_label),
    )
    fig_dict = fig.to_dict()
    chart_spec = sanitize_for_json(
        {
            "chart_type": "line",
            "title": chart_title,
            "data": fig_dict["data"],
            "layout": fig_dict["layout"],
            "notes": notes,
        }
    )
    metadata = sanitize_for_json(
        {
            "chart_type": "line",
            "title": chart_title,
            "x_column": x_column,
            "y_column": y_column,
            "point_count": len(x_vals),
            "total_points": total_points,
            "min_y": float(min(y_vals)),
            "max_y": float(max(y_vals)),
            "notes": notes,
        }
    )
    return chart_spec, metadata


def _build_scatter_chart(
    df: pd.DataFrame,
    x_column: str,
    y_column: str | None,
    title: str | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    _validate_numeric_column(df, x_column, "x_column")
    if not y_column:
        raise ToolValidationError("A numeric 'y_column' is required for a scatter plot.")
    _validate_numeric_column(df, y_column, "y_column")

    work = pd.DataFrame({"__x__": df[x_column].copy(), "__y__": df[y_column].copy()})
    before_rows = len(work)
    work = work.dropna(subset=["__x__", "__y__"]).copy()
    excluded_nulls = before_rows - len(work)

    if len(work) == 0:
        raise ToolValidationError(
            f"No valid numeric pairs of '{x_column}' and '{y_column}' are available for a scatter plot."
        )

    x_num = work["__x__"].astype("float64")
    y_num = work["__y__"].astype("float64")
    finite_mask = np.isfinite(x_num.to_numpy()) & np.isfinite(y_num.to_numpy())
    excluded_non_finite = int((~finite_mask).sum())
    work = work.loc[finite_mask].copy()
    work["__x__"] = x_num.loc[finite_mask]
    work["__y__"] = y_num.loc[finite_mask]

    if len(work) == 0:
        raise ToolValidationError(
            f"No finite numeric pairs of '{x_column}' and '{y_column}' are available for a scatter plot."
        )

    notes: list[str] = []
    if excluded_nulls > 0:
        notes.append(f"Excluded {excluded_nulls} row(s) with missing values.")
    if excluded_non_finite > 0:
        notes.append(f"Excluded {excluded_non_finite} row(s) with non-finite values.")

    total_points = len(work)
    if total_points > MAX_SCATTER_POINTS:
        indices = np.linspace(0, total_points - 1, MAX_SCATTER_POINTS, dtype=int)
        work = work.iloc[indices].reset_index(drop=True)
        notes.append(
            f"Uniformly sampled {MAX_SCATTER_POINTS} of {total_points} points for display."
        )

    x_vals = [float(v) for v in work["__x__"].tolist()]
    y_vals = [float(v) for v in work["__y__"].tolist()]

    chart_title = _clean_text(title or f"{y_column} vs {x_column}")
    fig = go.Figure(
        data=[
            go.Scatter(
                x=x_vals,
                y=y_vals,
                mode="markers",
                marker={"color": "#2563eb", "size": 7, "opacity": 0.8},
                name=f"{y_column} vs {x_column}",
            )
        ],
        layout=_base_layout(chart_title, x_column, y_column),
    )
    fig_dict = fig.to_dict()
    chart_spec = sanitize_for_json(
        {
            "chart_type": "scatter",
            "title": chart_title,
            "data": fig_dict["data"],
            "layout": fig_dict["layout"],
            "notes": notes,
        }
    )
    metadata = sanitize_for_json(
        {
            "chart_type": "scatter",
            "title": chart_title,
            "x_column": x_column,
            "y_column": y_column,
            "point_count": len(x_vals),
            "total_points": total_points,
            "notes": notes,
        }
    )
    return chart_spec, metadata


def build_chart_spec(
    df: pd.DataFrame,
    chart_type: str,
    x_column: str,
    y_column: str | None = None,
    top_n: int = 15,
    nbins: int = 20,
    title: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build a deterministic, JSON-serializable Plotly chart specification (FR-07).

    Returns (chart_spec, metadata). Never mutates the input DataFrame.
    """
    if not isinstance(chart_type, str) or chart_type.strip().lower() not in ALLOWED_CHART_TYPES:
        allowed = ", ".join(sorted(ALLOWED_CHART_TYPES))
        raise ToolValidationError(
            f"Unsupported chart_type '{chart_type}'. Approved chart types: {allowed}."
        )
    normalized_type = chart_type.strip().lower()

    if title is not None and not isinstance(title, str):
        raise ToolValidationError("Parameter 'title' must be a string.")

    if normalized_type == "bar":
        valid_top_n = _validate_int_range(top_n, "top_n", 1, MAX_TOP_N)
        return _build_bar_chart(df, x_column, y_column, valid_top_n, title)
    if normalized_type == "histogram":
        return _build_histogram_chart(df, x_column, nbins, title)
    if normalized_type == "line":
        return _build_line_chart(df, x_column, y_column, title)
    return _build_scatter_chart(df, x_column, y_column, title)
