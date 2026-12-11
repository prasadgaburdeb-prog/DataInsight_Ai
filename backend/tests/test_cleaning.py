"""Unit and API integration tests for Phase 6B data-cleaning engine & endpoints (FR-08)."""

from __future__ import annotations

import io
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.analytics.cleaning import (
    apply_cleaning,
    diagnose_dataset,
    preview_cleaning,
)
from app.analytics.exceptions import ToolValidationError
from app.analytics.profiling import build_dataset_overview
from app.main import create_app
from app.services.session_store import InMemorySessionStore


def _make_messy_df() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "region": [" North ", "South", " North ", "East", None, "West", "South"],
            "revenue": [100.0, 120.0, 100.0, 110.0, np.nan, 115.0, 950.0],
            "units": [2, 3, 2, 4, 2, 3, 2],
            "flag": [True, False, True, False, True, False, True],
            "mixed_str": ["100", "200", "100", "N/A", "300", "invalid", "400"],
        }
    )


# ---------------------------------------------------------------------------
# Unit tests: diagnose_dataset
# ---------------------------------------------------------------------------


def test_diagnose_dataset_detects_all_issue_types_and_is_json_safe() -> None:
    df = _make_messy_df()
    snapshot = df.copy(deep=True)

    report = diagnose_dataset(df)

    # Strict JSON serializability (no NaN / Inf / NumPy scalars)
    encoded = json.dumps(report, allow_nan=False)
    assert isinstance(encoded, str)

    # Input DataFrame must never be mutated
    pd.testing.assert_frame_equal(df, snapshot)

    # Missing values
    missing_by_col = {item["column"]: item for item in report["missing_values"]}
    assert set(missing_by_col.keys()) == {"region", "revenue"}
    assert missing_by_col["region"]["null_count"] == 1
    assert missing_by_col["revenue"]["null_count"] == 1
    assert missing_by_col["revenue"]["null_percentage"] == pytest.approx(14.29, abs=0.01)

    # Exact duplicates (row 0 and row 2 are identical)
    assert report["duplicate_row_count"] == 1

    # Outliers: revenue=950.0 is an IQR outlier; boolean 'flag' must not be treated as numeric
    outlier_by_col = {item["column"]: item for item in report["outliers"]}
    assert "revenue" in outlier_by_col
    assert outlier_by_col["revenue"]["outlier_count"] == 1
    assert "flag" not in outlier_by_col

    # Inconsistent types: mixed_str has numeric-like strings mixed with non-numeric strings
    inconsistent_by_col = {item["column"]: item for item in report["inconsistent_types"]}
    assert "mixed_str" in inconsistent_by_col
    assert "numeric-like" in inconsistent_by_col["mixed_str"]["details"]


def test_diagnose_dataset_detects_mixed_python_types() -> None:
    df = pd.DataFrame({"code": [101, "ABC", 102, "DEF"]})
    report = diagnose_dataset(df)
    assert len(report["inconsistent_types"]) == 1
    assert report["inconsistent_types"][0]["column"] == "code"
    assert "Mixed Python types" in report["inconsistent_types"][0]["details"]


# ---------------------------------------------------------------------------
# Unit tests: preview_cleaning & apply_cleaning (all 5 operations)
# ---------------------------------------------------------------------------


def test_drop_duplicates_preview_and_apply_preserve_original() -> None:
    df = _make_messy_df()
    snapshot = df.copy(deep=True)

    preview = preview_cleaning(df, operation="drop_duplicates")
    pd.testing.assert_frame_equal(df, snapshot)
    assert preview["before_row_count"] == 7
    assert preview["after_row_count"] == 6
    assert preview["rows_affected"] == 1
    assert preview["before_duplicate_rows"] == 1
    assert preview["after_duplicate_rows"] == 0
    json.dumps(preview, allow_nan=False)

    cleaned, summary = apply_cleaning(df, operation="drop_duplicates")
    pd.testing.assert_frame_equal(df, snapshot)
    assert len(cleaned) == 6
    assert int(cleaned.duplicated().sum()) == 0
    assert summary == preview


def test_drop_missing_rows_all_and_specific_column() -> None:
    df = _make_messy_df()
    snapshot = df.copy(deep=True)

    cleaned_col, summary_col = apply_cleaning(df, operation="drop_missing_rows", column="revenue")
    pd.testing.assert_frame_equal(df, snapshot)
    assert summary_col["before_row_count"] == 7
    assert summary_col["after_row_count"] == 6
    assert summary_col["rows_affected"] == 1
    assert int(cleaned_col["revenue"].isna().sum()) == 0

    cleaned_all, summary_all = apply_cleaning(df, operation="drop_missing_rows")
    assert summary_all["after_row_count"] == 6
    assert summary_all["after_null_total"] == 0
    assert int(cleaned_all.isna().sum().sum()) == 0


@pytest.mark.parametrize(
    ("column", "strategy", "fill_value", "expected"),
    [
        ("revenue", "mean", None, pytest.approx((100 + 120 + 100 + 110 + 115 + 950) / 6)),
        ("revenue", "median", None, pytest.approx(112.5)),
        ("region", "mode", None, " North "),
        ("region", "constant", "Unknown", "Unknown"),
        ("revenue", "constant", "0", pytest.approx(0.0)),
    ],
)
def test_fill_missing_all_strategies(
    column: str,
    strategy: str,
    fill_value: object,
    expected: object,
) -> None:
    df = _make_messy_df()
    snapshot = df.copy(deep=True)

    cleaned, summary = apply_cleaning(
        df,
        operation="fill_missing",
        column=column,
        strategy=strategy,
        fill_value=fill_value,
    )
    pd.testing.assert_frame_equal(df, snapshot)
    assert summary["rows_affected"] == 1
    assert summary["cells_affected"] == 1
    assert summary["after_null_total"] == summary["before_null_total"] - 1
    assert cleaned.loc[4, column] == expected
    json.dumps(summary, allow_nan=False)


def test_trim_whitespace_specific_and_all_columns() -> None:
    df = _make_messy_df()
    snapshot = df.copy(deep=True)

    cleaned, summary = apply_cleaning(df, operation="trim_whitespace", column="region")
    pd.testing.assert_frame_equal(df, snapshot)
    assert summary["rows_affected"] == 2
    assert summary["cells_affected"] == 2
    assert cleaned.loc[0, "region"] == "North"
    assert cleaned.loc[2, "region"] == "North"
    assert pd.isna(cleaned.loc[4, "region"])  # Null must remain null

    cleaned_all, summary_all = apply_cleaning(df, operation="trim_whitespace")
    assert summary_all["cells_affected"] == 2
    assert cleaned_all.loc[0, "region"] == "North"


def test_cap_outliers_iqr_clips_extreme_values() -> None:
    df = _make_messy_df()
    snapshot = df.copy(deep=True)

    cleaned, summary = apply_cleaning(df, operation="cap_outliers_iqr", column="revenue")
    pd.testing.assert_frame_equal(df, snapshot)
    assert summary["rows_affected"] == 1
    assert summary["cells_affected"] == 1
    assert cleaned.loc[6, "revenue"] < 950.0
    assert pd.isna(cleaned.loc[4, "revenue"])  # Null preserved
    # Re-diagnosing cleaned dataset should show 0 outliers in revenue
    after_diag = diagnose_dataset(cleaned)
    assert all(item["column"] != "revenue" for item in after_diag["outliers"])
    json.dumps(summary, allow_nan=False)


def test_cleaning_validation_errors() -> None:
    df = _make_messy_df()

    with pytest.raises(ToolValidationError):
        preview_cleaning(df, operation="drop_table")

    with pytest.raises(ToolValidationError):
        preview_cleaning(df, operation="drop_missing_rows", column="nonexistent")

    with pytest.raises(ToolValidationError):
        preview_cleaning(df, operation="fill_missing", column="revenue", strategy="invalid")

    with pytest.raises(ToolValidationError):
        preview_cleaning(df, operation="fill_missing", column="region", strategy="mean")

    with pytest.raises(ToolValidationError):
        preview_cleaning(df, operation="fill_missing", column="region", strategy="constant", fill_value=None)

    with pytest.raises(ToolValidationError):
        preview_cleaning(df, operation="fill_missing", column="revenue", strategy="constant", fill_value="abc")

    with pytest.raises(ToolValidationError):
        preview_cleaning(df, operation="trim_whitespace", column="revenue")

    with pytest.raises(ToolValidationError):
        preview_cleaning(df, operation="cap_outliers_iqr", column="region")

    small_df = pd.DataFrame({"x": [1.0, 2.0, 100.0]})
    with pytest.raises(ToolValidationError):
        preview_cleaning(small_df, operation="cap_outliers_iqr", column="x")


# ---------------------------------------------------------------------------
# Unit tests: InMemorySessionStore versioning & bounded undo stack
# ---------------------------------------------------------------------------


def test_session_store_bounded_undo_and_original_preservation() -> None:
    store = InMemorySessionStore(max_sessions=5, max_history=10)
    orig_df = pd.DataFrame({"val": [1, 2, 3]})
    orig_overview = build_dataset_overview(orig_df)

    session = store.create_session("test.csv", orig_df, orig_overview)
    assert session.version_number == 0
    assert not session.is_modified
    assert not session.can_undo

    # Apply 12 transformations; undo stack must stay bounded at 10
    for i in range(1, 13):
        next_df = pd.DataFrame({"val": [1 + i, 2 + i, 3 + i]})
        next_ov = build_dataset_overview(next_df)
        session = store.apply_transformation(session.session_id, next_df, next_ov, f"step {i}")
        assert session is not None

    assert session.version_number == 12
    assert len(session.history) == 10
    assert len(session.applied_steps) == 12
    # Original df must remain completely untouched
    pd.testing.assert_frame_equal(session.original_df, orig_df)

    # Undo 10 times succeeds; 11th undo raises ToolValidationError
    for _ in range(10):
        session = store.undo_transformation(session.session_id)
        assert session is not None
    assert session.version_number == 2
    assert not session.can_undo

    with pytest.raises(ToolValidationError):
        store.undo_transformation(session.session_id)

    # Reset always restores exact original v0
    restored = store.reset_to_original(session.session_id)
    assert restored is not None
    assert restored.version_number == 0
    assert not restored.is_modified
    assert not restored.can_undo
    assert restored.applied_steps == ()
    pd.testing.assert_frame_equal(restored.df, orig_df)


# ---------------------------------------------------------------------------
# API integration tests: /quality, /cleaning/preview, /apply, /undo, /reset
# ---------------------------------------------------------------------------


def _upload_sample_csv(client: TestClient) -> tuple[str, dict[str, object]]:
    csv_bytes = (
        b"region,category,revenue,units\n"
        b" North ,Hardware,120.0,3\n"
        b"South,Software,200.0,2\n"
        b" North ,Hardware,120.0,3\n"
        b"East,Services,160.0,4\n"
        b"South,Hardware,80.0,1\n"
        b"West,Software,,2\n"
        b"East,Services,140.0,3\n"
        b",Software,100.0,1\n"
    )
    resp = client.post(
        "/api/upload",
        files={"file": ("sample_sales.csv", csv_bytes, "text/csv")},
    )
    assert resp.status_code == 200
    body = resp.json()
    return body["session_id"], body["overview"]


def test_api_quality_preview_apply_undo_reset_lifecycle() -> None:
    app = create_app(session_store=InMemorySessionStore(), require_auth=False)
    client = TestClient(app)

    session_id, orig_overview = _upload_sample_csv(client)
    assert orig_overview["row_count"] == 8
    assert orig_overview["duplicate_row_count"] == 1

    # 1. GET /quality
    q_resp = client.get(f"/api/dataset/{session_id}/quality")
    assert q_resp.status_code == 200
    quality = q_resp.json()
    assert quality["duplicate_row_count"] == 1
    assert {m["column"] for m in quality["missing_values"]} == {"region", "revenue"}
    assert quality["version_number"] == 0
    assert quality["is_modified"] is False
    assert quality["can_undo"] is False
    assert quality["applied_steps"] == []

    # 2. POST /cleaning/preview must NOT mutate active dataset
    prev_resp = client.post(
        f"/api/dataset/{session_id}/cleaning/preview",
        json={"operation": "drop_duplicates"},
    )
    assert prev_resp.status_code == 200
    preview = prev_resp.json()
    assert preview["operation"] == "drop_duplicates"
    assert preview["before_row_count"] == 8
    assert preview["after_row_count"] == 7
    assert preview["rows_affected"] == 1
    assert preview["before_duplicate_rows"] == 1
    assert preview["after_duplicate_rows"] == 0

    # Confirm dataset profile and quality are completely unchanged after preview
    assert client.get(f"/api/dataset/{session_id}").json() == orig_overview
    assert client.get(f"/api/dataset/{session_id}/quality").json()["version_number"] == 0

    # 3. POST /cleaning/apply (v1: drop_duplicates)
    apply1 = client.post(
        f"/api/dataset/{session_id}/cleaning/apply",
        json={"operation": "drop_duplicates"},
    )
    assert apply1.status_code == 200
    state1 = apply1.json()
    assert state1["overview"]["row_count"] == 7
    assert state1["overview"]["duplicate_row_count"] == 0
    assert state1["quality"]["version_number"] == 1
    assert state1["quality"]["is_modified"] is True
    assert state1["quality"]["can_undo"] is True
    assert len(state1["quality"]["applied_steps"]) == 1
    assert "Drop exact duplicate rows" in state1["message"]

    # Existing /api/dataset/{id} must transparently reflect v1
    assert client.get(f"/api/dataset/{session_id}").json()["row_count"] == 7

    # 4. POST /cleaning/apply (v2: fill_missing revenue with median)
    apply2 = client.post(
        f"/api/dataset/{session_id}/cleaning/apply",
        json={"operation": "fill_missing", "column": "revenue", "strategy": "median"},
    )
    assert apply2.status_code == 200
    state2 = apply2.json()
    assert state2["overview"]["null_counts"]["revenue"] == 0
    assert state2["quality"]["version_number"] == 2
    assert len(state2["quality"]["applied_steps"]) == 2

    # 5. POST /cleaning/undo -> reverts to v1
    undo1 = client.post(f"/api/dataset/{session_id}/cleaning/undo")
    assert undo1.status_code == 200
    u_state1 = undo1.json()
    assert u_state1["quality"]["version_number"] == 1
    assert u_state1["overview"]["null_counts"]["revenue"] == 1
    assert u_state1["overview"]["row_count"] == 7
    assert len(u_state1["quality"]["applied_steps"]) == 1

    # 6. POST /cleaning/reset -> restores exact original v0
    reset_resp = client.post(f"/api/dataset/{session_id}/cleaning/reset")
    assert reset_resp.status_code == 200
    r_state = reset_resp.json()
    assert r_state["overview"] == orig_overview
    assert r_state["quality"]["version_number"] == 0
    assert r_state["quality"]["is_modified"] is False
    assert r_state["quality"]["can_undo"] is False
    assert r_state["quality"]["applied_steps"] == []

    # 7. POST /cleaning/undo at version 0 -> 400 TOOL_VALIDATION_ERROR
    undo_err = client.post(f"/api/dataset/{session_id}/cleaning/undo")
    assert undo_err.status_code == 400
    assert undo_err.json()["error"]["code"] == "TOOL_VALIDATION_ERROR"


def test_api_cleaning_error_handling_404_and_400() -> None:
    app = create_app(session_store=InMemorySessionStore(), require_auth=False)
    client = TestClient(app)

    # 404 SESSION_NOT_FOUND on all 5 endpoints
    for method, path, payload in [
        ("GET", "/api/dataset/missing-session/quality", None),
        ("POST", "/api/dataset/missing-session/cleaning/preview", {"operation": "drop_duplicates"}),
        ("POST", "/api/dataset/missing-session/cleaning/apply", {"operation": "drop_duplicates"}),
        ("POST", "/api/dataset/missing-session/cleaning/undo", None),
        ("POST", "/api/dataset/missing-session/cleaning/reset", None),
    ]:
        resp = client.request(method, path, json=payload) if payload is not None else client.request(method, path)
        assert resp.status_code == 404
        assert resp.json()["error"]["code"] == "SESSION_NOT_FOUND"

    # 400 TOOL_VALIDATION_ERROR on invalid operation / column / strategy
    session_id, _ = _upload_sample_csv(client)
    for bad_payload in [
        {"operation": "eval_code"},
        {"operation": "drop_missing_rows", "column": "does_not_exist"},
        {"operation": "fill_missing", "column": "revenue", "strategy": "magic"},
        {"operation": "fill_missing", "column": "region", "strategy": "mean"},
        {"operation": "cap_outliers_iqr", "column": "region"},
    ]:
        prev_err = client.post(f"/api/dataset/{session_id}/cleaning/preview", json=bad_payload)
        assert prev_err.status_code == 400
        assert prev_err.json()["error"]["code"] == "TOOL_VALIDATION_ERROR"

        apply_err = client.post(f"/api/dataset/{session_id}/cleaning/apply", json=bad_payload)
        assert apply_err.status_code == 400
        assert apply_err.json()["error"]["code"] == "TOOL_VALIDATION_ERROR"


# ---------------------------------------------------------------------------
# Item 5: Downloadable Cleaned Datasets (CSV / XLSX) (SRS §11)
# ---------------------------------------------------------------------------


def test_api_export_cleaned_dataset_csv_and_xlsx_and_invalid_format() -> None:
    app = create_app(session_store=InMemorySessionStore(), require_auth=False)
    client = TestClient(app)

    session_id, _ = _upload_sample_csv(client)

    # Apply two cleaning steps: drop duplicates (8 -> 7 rows) and fill missing revenue with median
    r1 = client.post(f"/api/dataset/{session_id}/cleaning/apply", json={"operation": "drop_duplicates"})
    assert r1.status_code == 200
    r2 = client.post(
        f"/api/dataset/{session_id}/cleaning/apply",
        json={"operation": "fill_missing", "column": "revenue", "strategy": "median"},
    )
    assert r2.status_code == 200
    assert r2.json()["quality"]["version_number"] == 2

    # 1. Export CSV
    csv_resp = client.get(f"/api/dataset/{session_id}/export?format=csv")
    assert csv_resp.status_code == 200
    assert csv_resp.headers["content-type"].startswith("text/csv")
    assert csv_resp.headers["cache-control"] == "no-store"
    assert csv_resp.headers["content-disposition"] == 'attachment; filename="sample_sales_v2.csv"'
    exported_csv = pd.read_csv(io.BytesIO(csv_resp.content))
    assert len(exported_csv) == 7
    assert int(exported_csv["revenue"].isna().sum()) == 0

    # 2. Export XLSX
    xlsx_resp = client.get(f"/api/dataset/{session_id}/export?format=xlsx")
    assert xlsx_resp.status_code == 200
    assert (
        xlsx_resp.headers["content-type"]
        == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert xlsx_resp.headers["cache-control"] == "no-store"
    assert xlsx_resp.headers["content-disposition"] == 'attachment; filename="sample_sales_v2.xlsx"'
    exported_xlsx = pd.read_excel(io.BytesIO(xlsx_resp.content))
    assert len(exported_xlsx) == 7
    assert int(exported_xlsx["revenue"].isna().sum()) == 0
    assert list(exported_xlsx.columns) == list(exported_csv.columns)

    # 3. Invalid format -> 400 INVALID_EXPORT_FORMAT
    bad_fmt = client.get(f"/api/dataset/{session_id}/export?format=parquet")
    assert bad_fmt.status_code == 400
    assert bad_fmt.json()["error"]["code"] == "INVALID_EXPORT_FORMAT"

    # 4. Unknown session -> 404 SESSION_NOT_FOUND
    missing_resp = client.get("/api/dataset/does-not-exist/export?format=csv")
    assert missing_resp.status_code == 404
    assert missing_resp.json()["error"]["code"] == "SESSION_NOT_FOUND"


def test_api_export_cross_user_404_and_audit_log(tmp_path: Path) -> None:
    db_path = tmp_path / "export_auth.db"
    storage_dir = tmp_path / "sessions"
    app = create_app(
        database_url=f"sqlite:///{db_path.as_posix()}",
        storage_dir=storage_dir,
    )
    try:
        client = TestClient(app)
        reg_a = client.post("/api/auth/register", json={"username": "export_alice", "password": "StrongPassword1!"})
        reg_b = client.post("/api/auth/register", json={"username": "export_bob", "password": "StrongPassword2!"})
        token_a = reg_a.json()["access_token"]
        token_b = reg_b.json()["access_token"]

        csv_bytes = b"region,revenue\nNorth,100\nSouth,200\n"
        up = client.post(
            "/api/upload",
            headers={"Authorization": f"Bearer {token_a}"},
            files={"file": ("owner_data.csv", csv_bytes, "text/csv")},
        )
        assert up.status_code == 200
        sid = up.json()["session_id"]

        # Cross-user export is denied with 404
        forbidden = client.get(
            f"/api/dataset/{sid}/export?format=csv",
            headers={"Authorization": f"Bearer {token_b}"},
        )
        assert forbidden.status_code == 404
        assert forbidden.json()["error"]["code"] == "SESSION_NOT_FOUND"

        # Owner export succeeds and records dataset_export audit log
        ok_resp = client.get(
            f"/api/dataset/{sid}/export?format=csv",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert ok_resp.status_code == 200
        logs_resp = client.get(
            "/api/audit-logs",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert logs_resp.status_code == 200
        export_logs = [entry for entry in logs_resp.json()["logs"] if entry["action"] == "dataset_export"]
        assert len(export_logs) == 1
        assert export_logs[0]["session_id"] == sid
        assert export_logs[0]["status"] == "ok"
    finally:
        if app.state.db_engine is not None:
            app.state.db_engine.dispose()
