"""Unit tests for deterministic Plotly chart specification generation (Phase 6A / FR-07)."""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

from app.analytics.charts import (
    MAX_SCATTER_POINTS,
    build_chart_spec,
)
from app.analytics.exceptions import ToolValidationError


def _sample_df() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "region": ["East", "South", "North", "East", "South", None, "West"],
            "category": ["Hardware", "Software", "Hardware", "Services", "Software", "Services", "Hardware"],
            "revenue": [160.0, 200.0, 120.0, 140.0, 80.0, 100.0, np.nan],
            "units": [4, 2, 3, 3, 1, 1, 2],
            "day": [1, 2, 3, 1, 2, 4, 5],
        }
    )


def test_bar_chart_grouped_sum_and_immutability() -> None:
    df = _sample_df()
    df_before = df.copy(deep=True)

    spec, meta = build_chart_spec(df, "bar", x_column="region", y_column="revenue", top_n=10)

    assert spec["chart_type"] == "bar"
    assert spec["data"][0]["type"] == "bar"
    # East=300, South=280, North=120
    assert spec["data"][0]["x"] == ["East", "South", "North"]
    assert spec["data"][0]["y"] == [300.0, 280.0, 120.0]
    assert meta["grand_total"] == pytest.approx(700.0)
    assert any("missing 'region'" in n for n in spec["notes"])
    assert any("missing 'revenue'" in n for n in spec["notes"])

    json.dumps(spec, allow_nan=False)
    json.dumps(meta, allow_nan=False)
    pd.testing.assert_frame_equal(df, df_before)


def test_bar_chart_category_frequencies() -> None:
    df = _sample_df()
    spec, meta = build_chart_spec(df, "bar", x_column="category", top_n=2)

    assert spec["chart_type"] == "bar"
    # Hardware=3, Services=2, Software=2 (tie at cutoff broken alphabetically -> Services)
    assert spec["data"][0]["x"] == ["Hardware", "Services"]
    assert spec["data"][0]["y"] == [3, 2]
    assert any("Tie detected" in n for n in spec["notes"])
    assert meta["mode"] == "category_frequency"
    json.dumps(spec, allow_nan=False)


def test_histogram_chart_handles_missing_and_non_finite() -> None:
    df = pd.DataFrame({"score": [10.0, 20.0, 20.0, 30.0, np.nan, float("inf")]})
    spec, meta = build_chart_spec(df, "histogram", x_column="score", nbins=4)

    assert spec["chart_type"] == "histogram"
    assert spec["data"][0]["type"] == "bar"
    assert sum(spec["data"][0]["y"]) == 4
    assert meta["count"] == 4
    assert any("missing" in n for n in spec["notes"])
    assert any("non-finite" in n for n in spec["notes"])
    json.dumps(spec, allow_nan=False)


def test_line_chart_aggregates_duplicate_x_deterministically() -> None:
    df = _sample_df()
    spec, meta = build_chart_spec(df, "line", x_column="day", y_column="revenue")

    assert spec["chart_type"] == "line"
    assert spec["data"][0]["type"] == "scatter"
    assert spec["data"][0]["mode"] == "lines+markers"
    # day=1 -> mean(160, 140) = 150.0; day=2 -> mean(200, 80) = 140.0; day=3 -> 120; day=4 -> 100
    assert spec["data"][0]["x"] == [1, 2, 3, 4]
    assert spec["data"][0]["y"] == [150.0, 140.0, 120.0, 100.0]
    assert any("Aggregated duplicate" in n for n in spec["notes"])
    assert meta["point_count"] == 4
    json.dumps(spec, allow_nan=False)


def test_scatter_chart_and_downsampling_cap() -> None:
    df = pd.DataFrame(
        {
            "x": np.arange(1500, dtype="float64"),
            "y": np.arange(1500, dtype="float64") * 2.0,
        }
    )
    spec, meta = build_chart_spec(df, "scatter", x_column="x", y_column="y")

    assert spec["chart_type"] == "scatter"
    assert spec["data"][0]["type"] == "scatter"
    assert spec["data"][0]["mode"] == "markers"
    assert len(spec["data"][0]["x"]) == MAX_SCATTER_POINTS
    assert meta["total_points"] == 1500
    assert any("Uniformly sampled" in n for n in spec["notes"])
    json.dumps(spec, allow_nan=False)


def test_chart_validation_errors_and_title_sanitization() -> None:
    df = _sample_df()

    # Unsupported chart type
    with pytest.raises(ToolValidationError, match="Unsupported chart_type"):
        build_chart_spec(df, "pie", x_column="region")

    # Missing column
    with pytest.raises(ToolValidationError, match="does not exist"):
        build_chart_spec(df, "bar", x_column="nonexistent")

    # Non-numeric column for histogram / scatter
    with pytest.raises(ToolValidationError, match="not numeric"):
        build_chart_spec(df, "histogram", x_column="region")

    with pytest.raises(ToolValidationError, match="not numeric"):
        build_chart_spec(df, "scatter", x_column="region", y_column="revenue")

    # Missing y_column for line/scatter
    with pytest.raises(ToolValidationError, match="y_column"):
        build_chart_spec(df, "line", x_column="day")

    # Title strips angle brackets
    spec, _ = build_chart_spec(
        df, "bar", x_column="category", title="<script>alert(1)</script>Top"
    )
    assert "<" not in spec["title"]
    assert ">" not in spec["title"]
