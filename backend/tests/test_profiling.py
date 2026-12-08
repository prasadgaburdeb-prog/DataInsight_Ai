"""Unit tests for deterministic dataset profiling (overview)."""

from __future__ import annotations

import json

import numpy as np
import pandas as pd

from app.analytics.profiling import build_dataset_overview


def _sample_df() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "region": ["North", "South", "East", "North", None, "West", "East", "North"],
            "category": ["A", "B", "A", "A", "C", "B", "C", "A"],
            "revenue": [100.0, 200.0, 150.0, 100.0, np.nan, 50.0, 150.0, 100.0],
            "active": [True, False, True, True, True, False, True, True],
            "order_date": pd.to_datetime(
                [
                    "2026-01-01",
                    "2026-01-02",
                    "2026-01-03",
                    "2026-01-01",
                    pd.NaT,
                    "2026-01-05",
                    "2026-01-06",
                    "2026-01-01",
                ]
            ),
        }
    )


def test_overview_exact_counts_and_immutability() -> None:
    df = _sample_df()
    df_before = df.copy(deep=True)

    overview = build_dataset_overview(df)

    # Exact assertions (rows 0, 3, 7 are identical -> 2 duplicate rows)
    assert overview["row_count"] == 8
    assert overview["column_count"] == 5
    assert overview["columns"] == ["region", "category", "revenue", "active", "order_date"]
    assert overview["null_counts"] == {
        "region": 1,
        "category": 0,
        "revenue": 1,
        "active": 0,
        "order_date": 1,
    }
    assert overview["duplicate_row_count"] == 2
    assert overview["numeric_columns"] == ["revenue"]
    assert "active" not in overview["numeric_columns"]

    # Strict JSON serializability (no NaN / Infinity / NumPy scalars)
    serialized = json.dumps(overview, allow_nan=False)
    assert isinstance(serialized, str)

    # Original DataFrame must remain untouched
    pd.testing.assert_frame_equal(df, df_before)


def test_overview_warnings_for_all_null_and_non_finite() -> None:
    df = pd.DataFrame(
        {
            "all_empty": [None, None, None],
            "metric": [1.0, float("inf"), -float("inf")],
        }
    )
    overview = build_dataset_overview(df)

    assert any("all_empty" in w for w in overview["warnings"])
    assert any("non-finite" in w and "metric" in w for w in overview["warnings"])
    json.dumps(overview, allow_nan=False)
