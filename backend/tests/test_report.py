"""Unit and API integration tests for Phase 6C PDF Report Export (SRS FR-09)."""

from __future__ import annotations

import base64
import json
import re
import struct
import zlib

import numpy as np
import pandas as pd
from fastapi.testclient import TestClient

from app.analytics.profiling import build_dataset_overview
from app.analytics.report import (
    MAX_CATEGORICAL_COLUMNS,
    MAX_CHART_PNG_BYTES,
    MAX_CHAT_ENTRIES,
    MAX_NUMERIC_COLUMNS,
    MAX_REPORT_CHARTS,
    build_report_context,
    generate_pdf_report,
    render_pdf_report,
    sanitize_pdf_text,
)
from app.main import create_app
from app.services.session_store import InMemorySessionStore


def _make_sample_df() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "region": ["North", "South", "North", "East", None, "West", "South"],
            "category": ["A", "B", "A", "C", "B", "A", "B"],
            "revenue": [100.0, 120.0, 100.0, 110.0, np.nan, 115.0, 950.0],
            "units": [2, 3, 2, 4, 2, 3, 2],
            "mixed_col": ["10", "20", "10", "N/A", "30", "bad", "40"],
        }
    )


def _extract_pdf_text_streams(pdf_bytes: bytes) -> str:
    """Decompress FlateDecode streams in PDF bytes to inspect rendered text."""
    chunks: list[str] = []
    for match in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", pdf_bytes, flags=re.DOTALL):
        raw_stream = match.group(1)
        try:
            decompressed = zlib.decompress(raw_stream)
        except zlib.error:
            decompressed = raw_stream
        chunks.append(decompressed.decode("latin-1", errors="ignore"))
    return "\n".join(chunks)


# ---------------------------------------------------------------------------
# Unit tests: build_report_context, sanitize_pdf_text, generate_pdf_report
# ---------------------------------------------------------------------------


def test_build_report_context_is_read_only_json_safe_and_separated() -> None:
    store = InMemorySessionStore()
    df = _make_sample_df()
    snapshot = df.copy(deep=True)
    overview = build_dataset_overview(df)
    session = store.create_session(filename="sales_q1.csv", df=df, overview=overview)

    chat_entries = [
        {
            "question": "What is the average revenue?",
            "answer": "The mean revenue is 249.17 across 6 non-null rows.",
            "tool_summary": [
                {
                    "tool": "get_numeric_summary",
                    "args": {"column": "revenue"},
                    "status": "ok",
                }
            ],
            "chart_titles": ["Revenue Distribution"],
        }
    ]

    context = build_report_context(session, chat_entries)

    # Input DataFrame must never be mutated
    pd.testing.assert_frame_equal(session.df, snapshot)

    # Context must be strictly JSON-serializable (no NaN / Inf / NumPy scalars)
    encoded = json.dumps(context, allow_nan=False)
    assert isinstance(encoded, str)

    # Dataset identity
    identity = context["dataset_identity"]
    assert identity["filename"] == "sales_q1.csv"
    assert identity["version_number"] == 0
    assert identity["is_modified"] is False
    assert identity["applied_steps"] == []
    assert "T" in identity["analysis_date_utc"]

    # Computed findings
    findings = context["computed_findings"]
    assert findings["overview"]["row_count"] == 7
    assert findings["overview"]["column_count"] == 5
    assert findings["overview"]["duplicate_row_count"] == 1
    assert len(findings["numeric_summaries"]) == 2
    assert len(findings["categorical_frequencies"]) == 3
    assert findings["data_quality"]["duplicate_row_count"] == 1
    assert len(findings["data_quality"]["missing_values"]) == 2
    assert len(findings["data_quality"]["outliers"]) == 1
    assert len(findings["data_quality"]["inconsistent_types"]) == 1

    # Limitations & caveats
    limitations_joined = " ".join(context["limitations_and_caveats"])
    assert "Deterministic Computation" in limitations_joined
    assert "Missing values" in limitations_joined
    assert "Duplicate rows" in limitations_joined
    assert "outliers" in limitations_joined.lower()
    assert "Inconsistent" in limitations_joined
    assert "MVP Local Session" in limitations_joined

    # Model explanations kept strictly separate
    assert len(context["model_explanations"]) == 1
    assert context["model_explanations"][0]["question"] == "What is the average revenue?"
    assert context["model_explanations"][0]["chart_titles"] == ["Revenue Distribution"]


def test_generate_pdf_report_valid_structure_and_section_separation() -> None:
    store = InMemorySessionStore()
    df = _make_sample_df()
    snapshot = df.copy(deep=True)
    session = store.create_session(
        filename="quarterly_sales.csv",
        df=df,
        overview=build_dataset_overview(df),
    )

    chat_entries = [
        {
            "question": "Which region has the highest count?",
            "answer": "North and South each appear twice in the dataset.",
            "tool_summary": [
                {
                    "tool": "get_category_frequencies",
                    "args": {"column": "region", "top_n": 5},
                    "status": "ok",
                }
            ],
            "chart_titles": ["Top Regions"],
        }
    ]

    pdf_bytes = generate_pdf_report(session, chat_entries)

    # DataFrame immutability
    pd.testing.assert_frame_equal(session.df, snapshot)

    # Valid PDF header & trailer
    assert isinstance(pdf_bytes, bytes)
    assert pdf_bytes.startswith(b"%PDF-")
    assert b"%%EOF" in pdf_bytes[-64:]

    # Rendered text clearly separates Computed Findings from Model-Generated Explanations
    extracted = _extract_pdf_text_streams(pdf_bytes)
    assert "Section 1: Computed Findings" in extracted
    assert "Section 2: Model-Generated Explanations" in extracted
    assert "Methodology & Limitations" in extracted
    assert "quarterly_sales.csv" in extracted
    assert "Top Regions" in extracted


def test_generate_pdf_report_handles_unicode_safely() -> None:
    store = InMemorySessionStore()
    df = pd.DataFrame(
        {
            "city": ["Z\u00fcrich", "S\u00e3o Paulo", "Tokyo \u6771\u4eac", "Caf\u00e9 \u2615"],
            "amount_\u20ac": [100.5, 250.0, 300.25, 420.75],
        }
    )
    session = store.create_session(
        filename="global_\u201csales\u201d_\u2014_2026.csv",
        df=df,
        overview=build_dataset_overview(df),
    )

    chat_entries = [
        {
            "question": "What\u2019s the trend \u2014 \u20ac vs \u20b9 \u2192 summary \U0001f4ca?",
            "answer": "\u2022 Growth is \u2265 15%\u2026 \u201cStrong\u201d performance across \u6771\u4eac & Z\u00fcrich \U0001f680.",
            "tool_summary": [{"tool": "get_numeric_summary", "args": {}, "status": "ok"}],
            "chart_titles": ["Trend \u2014 \u20ac Revenue \U0001f4c8"],
        }
    ]

    # Must never raise UnicodeEncodeError
    pdf_bytes = generate_pdf_report(session, chat_entries)
    assert pdf_bytes.startswith(b"%PDF-")
    assert b"%%EOF" in pdf_bytes[-64:]

    sanitized = sanitize_pdf_text("Smart \u201cquotes\u201d \u2014 \u20ac100 \u2192 \U0001f680")
    sanitized.encode("latin-1")
    assert '"quotes"' in sanitized
    assert "--" in sanitized
    assert "EUR100" in sanitized
    assert "->" in sanitized


def test_report_context_caps_columns_and_chat_entries() -> None:
    store = InMemorySessionStore()
    data: dict[str, list[object]] = {}
    for i in range(20):
        data[f"num_{i}"] = [float(i), float(i + 1), float(i + 2), float(i + 3)]
    for i in range(8):
        data[f"cat_{i}"] = [f"v{i}_a", f"v{i}_b", f"v{i}_a", f"v{i}_c"]
    df = pd.DataFrame(data)
    session = store.create_session(
        filename="wide_dataset.csv",
        df=df,
        overview=build_dataset_overview(df),
    )

    many_entries = [
        {"question": f"Q{i}", "answer": f"A{i}"}
        for i in range(MAX_CHAT_ENTRIES + 10)
    ]
    context = build_report_context(session, many_entries)

    assert len(context["computed_findings"]["numeric_summaries"]) == MAX_NUMERIC_COLUMNS
    assert len(context["computed_findings"]["categorical_frequencies"]) == MAX_CATEGORICAL_COLUMNS
    assert len(context["model_explanations"]) == MAX_CHAT_ENTRIES

    pdf_bytes = render_pdf_report(context)
    assert pdf_bytes.startswith(b"%PDF-")
    assert b"%%EOF" in pdf_bytes[-64:]


# ---------------------------------------------------------------------------
# API integration tests: POST /api/dataset/{session_id}/report/pdf
# ---------------------------------------------------------------------------


def _upload_sample_csv(client: TestClient, filename: str = "sales report (Q1 2026)!.csv") -> str:
    csv_bytes = (
        "region,revenue,units\n"
        "North,100,2\n"
        "South,120,3\n"
        "North,100,2\n"
        "East,950,5\n"
    ).encode("utf-8")
    resp = client.post(
        "/api/upload",
        files={"file": (filename, csv_bytes, "text/csv")},
    )
    assert resp.status_code == 200
    return resp.json()["session_id"]


def test_pdf_report_endpoint_empty_messages_and_safe_filename() -> None:
    app = create_app(
        session_store=InMemorySessionStore(),
        cors_origins=["http://localhost:5173"],
        require_auth=False,
    )
    client = TestClient(app)
    session_id = _upload_sample_csv(client, filename="sales report (Q1 2026)!.csv")

    resp = client.post(
        f"/api/dataset/{session_id}/report/pdf",
        json={"messages": []},
        headers={"Origin": "http://localhost:5173"},
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/pdf"
    assert resp.headers["cache-control"] == "no-store"
    assert (
        resp.headers["content-disposition"]
        == 'attachment; filename="sales_report_Q1_2026_report.pdf"'
    )
    assert "Content-Disposition" in resp.headers.get("access-control-expose-headers", "")
    assert resp.content.startswith(b"%PDF-")
    assert b"%%EOF" in resp.content[-64:]


def test_pdf_report_endpoint_populated_messages_and_chart_titles() -> None:
    app = create_app(session_store=InMemorySessionStore(), require_auth=False)
    client = TestClient(app)
    session_id = _upload_sample_csv(client, filename="clean_data.csv")

    payload = {
        "messages": [
            {
                "question": "Summarize revenue by region.",
                "answer": "East leads with 950 total revenue.",
                "tool_summary": [
                    {
                        "tool": "get_grouped_sum",
                        "args": {"group_by_column": "region", "value_column": "revenue"},
                        "status": "ok",
                    }
                ],
                "chart_titles": ["Revenue by Region (Bar Chart)"],
            }
        ]
    }
    resp = client.post(f"/api/dataset/{session_id}/report/pdf", json=payload)
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/pdf"
    assert resp.headers["content-disposition"] == 'attachment; filename="clean_data_report.pdf"'
    assert resp.content.startswith(b"%PDF-")
    assert b"%%EOF" in resp.content[-64:]

    extracted = _extract_pdf_text_streams(resp.content)
    assert "Revenue by Region" in extracted
    assert "get_grouped_sum" in extracted


def test_pdf_report_endpoint_unknown_session_returns_404() -> None:
    app = create_app(session_store=InMemorySessionStore(), require_auth=False)
    client = TestClient(app)

    resp = client.post(
        "/api/dataset/nonexistent-session-id/report/pdf",
        json={"messages": []},
    )
    assert resp.status_code == 404
    body = resp.json()
    assert body["error"]["code"] == "SESSION_NOT_FOUND"


def test_pdf_report_endpoint_too_many_messages_returns_400() -> None:
    app = create_app(session_store=InMemorySessionStore(), require_auth=False)
    client = TestClient(app)
    session_id = _upload_sample_csv(client, filename="limits.csv")

    too_many = [
        {"question": f"Question {i}", "answer": f"Answer {i}"}
        for i in range(MAX_CHAT_ENTRIES + 1)
    ]
    resp = client.post(
        f"/api/dataset/{session_id}/report/pdf",
        json={"messages": too_many},
    )
    assert resp.status_code == 400
    body = resp.json()
    assert body["error"]["code"] == "REPORT_TOO_MANY_MESSAGES"


def _make_minimal_png(width: int = 8, height: int = 4) -> bytes:
    """Create a valid minimal RGB PNG image in memory without external dependencies."""
    def _chunk(chunk_type: bytes, data: bytes) -> bytes:
        body = chunk_type + data
        crc = zlib.crc32(body) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + body + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw_rows = b"".join(b"\x00" + (b"\x20\x60\xc0" * width) for _ in range(height))
    idat = zlib.compress(raw_rows)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def test_pdf_report_endpoint_does_not_leak_secrets(monkeypatch) -> None:
    secret_val = "AIzaSySuperSecretKeyDoNotLeak12345"
    monkeypatch.setenv("GEMINI_API_KEY", secret_val)

    app = create_app(session_store=InMemorySessionStore(), require_auth=False)
    client = TestClient(app)
    session_id = _upload_sample_csv(client, filename="no_secrets.csv")

    resp = client.post(
        f"/api/dataset/{session_id}/report/pdf",
        json={"messages": [{"question": "Overview?", "answer": "Looks good."}]},
    )
    assert resp.status_code == 200
    assert secret_val.encode("utf-8") not in resp.content
    assert secret_val not in _extract_pdf_text_streams(resp.content)


# ---------------------------------------------------------------------------
# Item 4: Embedded Chart PNGs in PDF Reports (FR-09)
# ---------------------------------------------------------------------------


def test_pdf_report_embeds_valid_chart_pngs_in_section_1() -> None:
    app = create_app(session_store=InMemorySessionStore(), require_auth=False)
    client = TestClient(app)
    session_id = _upload_sample_csv(client, filename="charts_sales.csv")

    png_b64 = base64.b64encode(_make_minimal_png(16, 8)).decode("ascii")
    data_url = f"data:image/png;base64,{png_b64}"

    payload = {
        "messages": [{"question": "Show revenue by region", "answer": "East leads."}],
        "chart_images": [
            {"title": "Revenue by Region", "png_base64": data_url},
            {"title": "Units Distribution \u2014 Q1 \u20ac", "png_base64": png_b64},
        ],
    }
    resp = client.post(f"/api/dataset/{session_id}/report/pdf", json=payload)
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/pdf"
    assert resp.content.startswith(b"%PDF-")
    assert b"%%EOF" in resp.content[-64:]
    # Confirm fpdf2 embedded actual image XObjects
    assert b"/Subtype /Image" in resp.content

    extracted = _extract_pdf_text_streams(resp.content)
    assert "1.5 Computed Visualizations" in extracted
    assert "Figure 1: Revenue by Region" in extracted
    assert "Figure 2: Units Distribution -- Q1 EUR" in extracted
    # Embedded visualizations must appear inside Section 1 before Section 2
    assert extracted.index("1.5 Computed Visualizations") < extracted.index(
        "Section 2: Model-Generated Explanations"
    )


def test_pdf_report_backward_compatible_without_chart_images() -> None:
    app = create_app(session_store=InMemorySessionStore(), require_auth=False)
    client = TestClient(app)
    session_id = _upload_sample_csv(client, filename="no_charts.csv")

    resp = client.post(
        f"/api/dataset/{session_id}/report/pdf",
        json={"messages": []},
    )
    assert resp.status_code == 200
    assert resp.content.startswith(b"%PDF-")
    extracted = _extract_pdf_text_streams(resp.content)
    assert "1.5 Computed Visualizations" not in extracted


def test_pdf_report_rejects_invalid_non_png_oversized_and_too_many_charts() -> None:
    app = create_app(session_store=InMemorySessionStore(), require_auth=False)
    client = TestClient(app)
    session_id = _upload_sample_csv(client, filename="invalid_charts.csv")

    # 1. Invalid base64
    resp_bad_b64 = client.post(
        f"/api/dataset/{session_id}/report/pdf",
        json={
            "messages": [],
            "chart_images": [{"title": "Bad B64", "png_base64": "not-valid-base64!!!"}],
        },
    )
    assert resp_bad_b64.status_code == 400
    assert resp_bad_b64.json()["error"]["code"] == "INVALID_CHART_IMAGE"

    # 2. Valid base64 but non-PNG content (e.g. JPEG / plain text)
    fake_jpeg_b64 = base64.b64encode(b"\xff\xd8\xff\xe0JFIF_NOT_A_PNG").decode("ascii")
    resp_non_png = client.post(
        f"/api/dataset/{session_id}/report/pdf",
        json={
            "messages": [],
            "chart_images": [{"title": "Fake JPEG", "png_base64": fake_jpeg_b64}],
        },
    )
    assert resp_non_png.status_code == 400
    assert resp_non_png.json()["error"]["code"] == "INVALID_CHART_IMAGE"

    # 3. Oversized PNG payload (> MAX_CHART_PNG_BYTES)
    oversized_bytes = b"\x89PNG\r\n\x1a\n" + (b"\x00" * MAX_CHART_PNG_BYTES)
    oversized_b64 = base64.b64encode(oversized_bytes).decode("ascii")
    resp_oversized = client.post(
        f"/api/dataset/{session_id}/report/pdf",
        json={
            "messages": [],
            "chart_images": [{"title": "Huge PNG", "png_base64": oversized_b64}],
        },
    )
    assert resp_oversized.status_code == 400
    assert resp_oversized.json()["error"]["code"] == "INVALID_CHART_IMAGE"

    # 4. More than MAX_REPORT_CHARTS charts
    valid_b64 = base64.b64encode(_make_minimal_png()).decode("ascii")
    too_many_charts = [
        {"title": f"Chart {i}", "png_base64": valid_b64}
        for i in range(MAX_REPORT_CHARTS + 1)
    ]
    resp_too_many = client.post(
        f"/api/dataset/{session_id}/report/pdf",
        json={"messages": [], "chart_images": too_many_charts},
    )
    assert resp_too_many.status_code == 400
    assert resp_too_many.json()["error"]["code"] == "INVALID_CHART_IMAGE"
