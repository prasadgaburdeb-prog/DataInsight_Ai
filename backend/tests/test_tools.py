"""Unit tests for deterministic Pandas analytics tools (FR-03)."""

from __future__ import annotations

import json
import math

import numpy as np
import pandas as pd
import pytest

from app.analytics.exceptions import ToolValidationError
from app.analytics.tools import (
    get_category_frequencies,
    get_dataset_overview,
    get_grouped_sum,
    get_numeric_summary,
)


def _known_dataset() -> pd.DataFrame:
    """Small deterministic fixture with ties, missing values, and known aggregates.

    revenue non-null values: [10.0, 20.0, 30.0, 40.0, 20.0]
      count = 5, null_count = 2
      mean = 120 / 5 = 24.0
      median = 20.0
      min = 10.0, max = 40.0
      sample variance = ((10-24)^2 + (20-24)^2 + (30-24)^2 + (40-24)^2 + (20-24)^2) / 4
                      = (196 + 16 + 36 + 256 + 16) / 4 = 520 / 4 = 130.0
      std = sqrt(130.0)

    category non-null values: ["Beta", "Alpha", "Beta", "Alpha", "Gamma", "Delta"]
      Alpha: 2, Beta: 2 (tie!), Delta: 1, Gamma: 1 (tie!)
      null_count = 1, non_null_count = 6

    grouped sum (region -> revenue):
      East: 40.0 (row 3) + 20.0 (row 4) -> wait: row 4 has region=None!
      Let's make exact grouped values clear:
        Row 0: region="South", category="Beta",  revenue=10.0
        Row 1: region="North", category="Alpha", revenue=20.0
        Row 2: region="South", category="Beta",  revenue=30.0  -> South sum = 40.0 (2 rows)
        Row 3: region="North", category="Alpha", revenue=20.0  -> North sum = 40.0 (2 rows) [TIE with South!]
        Row 4: region="West",  category="Gamma", revenue=np.nan -> excluded null value
        Row 5: region=None,    category="Delta", revenue=40.0  -> excluded null group
        Row 6: region="East",  category=None,    revenue=np.nan -> excluded null value
    """
    return pd.DataFrame(
        {
            "region": ["South", "North", "South", "North", "West", None, "East"],
            "category": ["Beta", "Alpha", "Beta", "Alpha", "Gamma", "Delta", None],
            "revenue": [10.0, 20.0, 30.0, 20.0, np.nan, 40.0, np.nan],
            "is_vip": [True, False, True, False, True, False, True],
        }
    )


def test_numeric_summary_exact_values_and_immutability() -> None:
    df = _known_dataset()
    df_before = df.copy(deep=True)

    result = get_numeric_summary(df, "revenue")

    assert result["column"] == "revenue"
    assert result["total_rows"] == 7
    assert result["count"] == 5
    assert result["null_count"] == 2
    assert result["non_finite_count"] == 0
    assert result["mean"] == pytest.approx(24.0)
    assert result["median"] == pytest.approx(20.0)
    assert result["min"] == pytest.approx(10.0)
    assert result["max"] == pytest.approx(40.0)
    assert result["std"] == pytest.approx(math.sqrt(130.0))

    json.dumps(result, allow_nan=False)
    pd.testing.assert_frame_equal(df, df_before)


def test_numeric_summary_handles_inf_single_value_and_all_null() -> None:
    df = pd.DataFrame(
        {
            "with_inf": [10.0, float("inf"), -float("inf"), 30.0, np.nan],
            "single_val": [42.0, np.nan, np.nan, np.nan, np.nan],
            "all_null": [np.nan, np.nan, np.nan, np.nan, np.nan],
        }
    )
    df_before = df.copy(deep=True)

    res_inf = get_numeric_summary(df, "with_inf")
    assert res_inf["count"] == 2
    assert res_inf["null_count"] == 1
    assert res_inf["non_finite_count"] == 2
    assert res_inf["mean"] == pytest.approx(20.0)
    assert res_inf["median"] == pytest.approx(20.0)
    assert res_inf["min"] == pytest.approx(10.0)
    assert res_inf["max"] == pytest.approx(30.0)
    assert res_inf["std"] == pytest.approx(math.sqrt(200.0))
    json.dumps(res_inf, allow_nan=False)

    res_single = get_numeric_summary(df, "single_val")
    assert res_single["count"] == 1
    assert res_single["mean"] == pytest.approx(42.0)
    assert res_single["std"] is None
    json.dumps(res_single, allow_nan=False)

    res_empty = get_numeric_summary(df, "all_null")
    assert res_empty["count"] == 0
    assert res_empty["mean"] is None
    assert res_empty["std"] is None
    assert "note" in res_empty
    json.dumps(res_empty, allow_nan=False)

    pd.testing.assert_frame_equal(df, df_before)


def test_numeric_summary_validation_errors() -> None:
    df = _known_dataset()

    with pytest.raises(ToolValidationError, match="does not exist"):
        get_numeric_summary(df, "missing_col")

    with pytest.raises(ToolValidationError, match="not numeric"):
        get_numeric_summary(df, "region")

    with pytest.raises(ToolValidationError, match="not numeric"):
        get_numeric_summary(df, "is_vip")


def test_category_frequencies_exact_counts_and_deterministic_ties() -> None:
    df = _known_dataset()
    df_before = df.copy(deep=True)

    # Full ranking: Alpha (2), Beta (2), Delta (1), Gamma (1)
    result_all = get_category_frequencies(df, "category", top_n=10)
    assert result_all["total_rows"] == 7
    assert result_all["non_null_count"] == 6
    assert result_all["null_count"] == 1
    assert result_all["unique_count"] == 4
    assert result_all["has_ties_at_cutoff"] is False
    assert result_all["frequencies"] == [
        {"value": "Alpha", "count": 2, "percentage": 33.33},
        {"value": "Beta", "count": 2, "percentage": 33.33},
        {"value": "Delta", "count": 1, "percentage": 16.67},
        {"value": "Gamma", "count": 1, "percentage": 16.67},
    ]
    json.dumps(result_all, allow_nan=False)

    # Cutoff across a tie (top_n=1 splits Alpha and Beta which both have count 2)
    result_cut = get_category_frequencies(df, "category", top_n=1)
    assert result_cut["frequencies"] == [{"value": "Alpha", "count": 2, "percentage": 33.33}]
    assert result_cut["has_ties_at_cutoff"] is True
    json.dumps(result_cut, allow_nan=False)

    pd.testing.assert_frame_equal(df, df_before)


def test_category_frequencies_timestamps_and_validation() -> None:
    df = pd.DataFrame(
        {"dt": pd.to_datetime(["2026-01-01", "2026-01-01", pd.NaT, "2026-01-02"])}
    )
    res = get_category_frequencies(df, "dt", top_n=5)
    assert res["null_count"] == 1
    assert res["frequencies"][0]["count"] == 2
    assert res["frequencies"][0]["value"].startswith("2026-01-01")
    json.dumps(res, allow_nan=False)

    with pytest.raises(ToolValidationError):
        get_category_frequencies(df, "dt", top_n=0)

    with pytest.raises(ToolValidationError):
        get_category_frequencies(df, "dt", top_n=True)

    with pytest.raises(ToolValidationError):
        get_category_frequencies(df, "unknown_col")


def test_grouped_sum_exact_values_ties_and_missing_data() -> None:
    df = _known_dataset()
    df_before = df.copy(deep=True)

    # North=40.0 (2 rows), South=40.0 (2 rows) -> tie broken alphabetically: North then South
    # Excluded: 1 null group row (row 5), 2 null value rows (rows 4 and 6)
    result = get_grouped_sum(df, "region", "revenue", top_n=10)
    assert result["total_groups"] == 2
    assert result["excluded_null_group_rows"] == 1
    assert result["excluded_null_value_rows"] == 2
    assert result["excluded_non_finite_rows"] == 0
    assert result["grand_total"] == pytest.approx(80.0)
    assert result["has_ties_at_cutoff"] is False
    assert result["groups"] == [
        {"group": "North", "sum": 40.0, "row_count": 2},
        {"group": "South", "sum": 40.0, "row_count": 2},
    ]
    json.dumps(result, allow_nan=False)

    # Cutoff across a tie
    result_cut = get_grouped_sum(df, "region", "revenue", top_n=1)
    assert result_cut["groups"] == [{"group": "North", "sum": 40.0, "row_count": 2}]
    assert result_cut["has_ties_at_cutoff"] is True

    pd.testing.assert_frame_equal(df, df_before)


def test_grouped_sum_excludes_non_finite_and_validates_columns() -> None:
    df = pd.DataFrame(
        {
            "grp": ["A", "A", "B"],
            "val": [10.0, float("inf"), 5.0],
            "label": ["x", "y", "z"],
        }
    )
    res = get_grouped_sum(df, "grp", "val")
    assert res["excluded_non_finite_rows"] == 1
    assert res["grand_total"] == pytest.approx(15.0)
    assert res["groups"] == [
        {"group": "A", "sum": 10.0, "row_count": 1},
        {"group": "B", "sum": 5.0, "row_count": 1},
    ]
    json.dumps(res, allow_nan=False)

    with pytest.raises(ToolValidationError):
        get_grouped_sum(df, "nonexistent", "val")

    with pytest.raises(ToolValidationError):
        get_grouped_sum(df, "grp", "label")


def test_get_dataset_overview_tool_wrapper() -> None:
    df = _known_dataset()
    overview = get_dataset_overview(df)
    assert overview["row_count"] == 7
    assert overview["column_count"] == 4
    json.dumps(overview, allow_nan=False)


def test_column_resolution_handles_survey_headers_and_rejects_ambiguous() -> None:
    df = pd.DataFrame(
        {
            "7. What\u2019s your main  problem?\n": ["Stress", "Sleep", "Stress"],
            "Score": [10.0, 20.0, 30.0],
        }
    )
    # Normalized match with ASCII apostrophe, collapsed spaces, and lowercase resolves unambiguously
    res = get_category_frequencies(df, "7. what's your main problem?", top_n=5)
    assert res["column"] == "7. What\u2019s your main  problem?\n"
    assert res["frequencies"][0] == {"value": "Stress", "count": 2, "percentage": 66.67}

    # Ambiguous normalized match must still raise ToolValidationError (never guess)
    ambig_df = pd.DataFrame({"Revenue ": [1.0, 2.0], " revenue": [3.0, 4.0]})
    with pytest.raises(ToolValidationError, match="ambiguous"):
        get_numeric_summary(ambig_df, "revenue")

