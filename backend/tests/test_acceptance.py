"""Phase 5 MVP Acceptance Tests covering SRS Section 9 & Section 10 (TC-01..TC-12).

Independently verified fixture values for docs/sample_sales.csv:
- Rows: 8, Columns: 4 (region, category, revenue, units)
- Null counts: region=1, category=0, revenue=1, units=0
- Duplicate rows: 1 (row 0 and row 2 are identical: North,Hardware,120.0,3)
- revenue non-null values: [120, 200, 120, 160, 80, 140, 100]
    count = 7, sum = 920.0, mean = 920.0 / 7 = 131.42857142857142, median = 120.0, min = 80.0, max = 200.0
- category frequencies (8 non-null):
    Hardware: 3 (37.5%), Software: 3 (37.5%) [TIE broken alphabetically: Hardware, Software], Services: 2 (25.0%)
- grouped sum (region -> revenue):
    East: 160 + 140 = 300.0 (2 rows)
    South: 200 + 80 = 280.0 (2 rows)
    North: 120 + 120 = 240.0 (2 rows)
    Excluded: 1 null group row (row 7), 1 null value row (row 5: West)
    Grand total = 820.0
"""

from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import openpyxl
import pytest
from fastapi.testclient import TestClient
from google.genai import types

from app.agents.data_agent import (
    AgentConfigurationError,
    AgentRateLimitError,
    AgentTimeoutError,
    DataAnalysisAgent,
)
from app.core.config import AnalyticsLimits, GeminiConfig
from app.main import create_app
from app.services.session_store import InMemorySessionStore

SAMPLE_CSV_PATH = Path(__file__).resolve().parents[2] / "docs" / "sample_sales.csv"


def _sample_xlsx_from_csv() -> bytes:
    lines = SAMPLE_CSV_PATH.read_text(encoding="utf-8").strip().splitlines()
    wb = openpyxl.Workbook()
    ws = wb.active
    for idx, line in enumerate(lines):
        cells = line.split(",")
        if idx == 0:
            ws.append(cells)
        else:
            parsed: list[object] = []
            for col_i, val in enumerate(cells):
                if val == "":
                    parsed.append(None)
                elif col_i == 2:
                    parsed.append(float(val))
                elif col_i == 3:
                    parsed.append(int(val))
                else:
                    parsed.append(val)
            ws.append(parsed)
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


class _EchoGroundedModels:
    """Deterministic fake Gemini model that selects the right tool and echoes tool output."""

    def __init__(self, tool_call: tuple[str, dict[str, Any]]) -> None:
        self._tool_call = tool_call
        self._step = 0
        self.last_tool_response: dict[str, Any] | None = None

    def generate_content(self, *, contents: list[Any], **_kwargs: Any) -> Any:
        if self._step == 0:
            self._step += 1
            name, args = self._tool_call
            part = types.Part.from_function_call(name=name, args=args)
            return SimpleNamespace(
                candidates=[SimpleNamespace(content=types.Content(role="model", parts=[part]))],
                text=None,
            )

        # Second turn: read exact deterministic tool output from function_response
        fn_resp = contents[-1].parts[0].function_response.response
        self.last_tool_response = fn_resp
        if not fn_resp.get("ok"):
            text = f"Unable to compute: {fn_resp.get('error')}"
        else:
            res = fn_resp["result"]
            if "row_count" in res:
                text = f"The dataset contains {res['row_count']} rows and {res['column_count']} columns."
            elif "mean" in res:
                text = f"The average {res['column']} is {res['mean']:.6f} across {res['count']} rows."
            elif "frequencies" in res:
                top = res["frequencies"][0]
                text = f"Top category in {res['column']} is {top['value']} with count {top['count']}."
            elif "groups" in res:
                parts = [f"{g['group']}={g['sum']:.1f}" for g in res["groups"]]
                text = f"Grouped sums: {', '.join(parts)} (grand total {res['grand_total']:.1f})."
            else:
                text = "Completed analysis."

        part = types.Part.from_text(text=text)
        return SimpleNamespace(
            candidates=[SimpleNamespace(content=types.Content(role="model", parts=[part]))],
            text=text,
        )


def _agent_for_tool(tool_name: str, args: dict[str, Any]) -> tuple[DataAnalysisAgent, _EchoGroundedModels]:
    models = _EchoGroundedModels((tool_name, args))
    client = SimpleNamespace(models=models)
    cfg = GeminiConfig(
        api_key="ACCEPTANCE_SECRET_KEY",
        model="gemini-acceptance-test",
        max_tool_calls=5,
        timeout_seconds=15,
    )
    return DataAnalysisAgent(config=cfg, client=client), models


def test_tc01_and_tc02_upload_csv_and_xlsx_match_independent_counts() -> None:
    app = create_app(session_store=InMemorySessionStore(), require_auth=False)
    client = TestClient(app)

    # TC-01: Valid CSV
    csv_resp = client.post(
        "/api/upload",
        files={"file": ("sample_sales.csv", SAMPLE_CSV_PATH.read_bytes(), "text/csv")},
    )
    assert csv_resp.status_code == 200
    csv_ov = csv_resp.json()["overview"]
    assert csv_ov["row_count"] == 8
    assert csv_ov["column_count"] == 4
    assert csv_ov["columns"] == ["region", "category", "revenue", "units"]
    assert csv_ov["null_counts"] == {"region": 1, "category": 0, "revenue": 1, "units": 0}
    assert csv_ov["duplicate_row_count"] == 1

    # TC-02: Valid XLSX from the same fixture
    xlsx_resp = client.post(
        "/api/upload",
        files={
            "file": (
                "sample_sales.xlsx",
                _sample_xlsx_from_csv(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert xlsx_resp.status_code == 200
    xlsx_ov = xlsx_resp.json()["overview"]
    assert xlsx_ov["row_count"] == 8
    assert xlsx_ov["column_count"] == 4
    assert xlsx_ov["null_counts"] == {"region": 1, "category": 0, "revenue": 1, "units": 0}
    assert xlsx_ov["duplicate_row_count"] == 1


def test_tc03_and_tc04_unsupported_and_oversized_files() -> None:
    app = create_app(
        analytics_limits=AnalyticsLimits(max_upload_size_mb=10),
        session_store=InMemorySessionStore(),
        require_auth=False,
    )
    client = TestClient(app)

    # TC-03: Unsupported extension -> 400
    r_ext = client.post(
        "/api/upload",
        files={"file": ("report.pdf", b"%PDF-1.4", "application/pdf")},
    )
    assert r_ext.status_code == 400
    assert r_ext.json()["error"]["code"] == "UNSUPPORTED_FILE"

    # TC-04: > 10 MB -> 413
    over_10mb = b"a,b\n" + (b"1,2\n" * 2_700_000)  # ~10.8 MB
    r_big = client.post(
        "/api/upload",
        files={"file": ("over10mb.csv", over_10mb, "text/csv")},
    )
    assert r_big.status_code == 413
    assert r_big.json()["error"]["code"] == "FILE_TOO_LARGE"


def test_tc05_to_tc09_end_to_end_grounded_questions() -> None:
    # TC-05: Row count
    agent_ov, models_ov = _agent_for_tool("get_dataset_overview", {})
    app = create_app(agent_factory=lambda: agent_ov, session_store=InMemorySessionStore(), require_auth=False)
    client = TestClient(app)
    sid = client.post(
        "/api/upload",
        files={"file": ("sample_sales.csv", SAMPLE_CSV_PATH.read_bytes(), "text/csv")},
    ).json()["session_id"]

    r5 = client.post("/api/chat", json={"session_id": sid, "question": "How many rows are there?"})
    assert r5.status_code == 200
    assert "8 rows" in r5.json()["answer"]
    assert models_ov.last_tool_response["result"]["row_count"] == 8

    # TC-06: Average numeric value (revenue -> 920 / 7 = 131.428571...)
    agent_num, models_num = _agent_for_tool("get_numeric_summary", {"column": "revenue"})
    app.state.agent_factory = lambda: agent_num
    r6 = client.post("/api/chat", json={"session_id": sid, "question": "What is the average revenue?"})
    assert r6.status_code == 200
    assert models_num.last_tool_response["result"]["mean"] == pytest.approx(920.0 / 7.0)
    assert "131.428571" in r6.json()["answer"]

    # TC-07: Top category (Hardware & Software tie at 3 -> Hardware first alphabetically)
    agent_cat, models_cat = _agent_for_tool("get_category_frequencies", {"column": "category", "top_n": 5})
    app.state.agent_factory = lambda: agent_cat
    r7 = client.post("/api/chat", json={"session_id": sid, "question": "What is the top category?"})
    assert r7.status_code == 200
    freqs = models_cat.last_tool_response["result"]["frequencies"]
    assert freqs == [
        {"value": "Hardware", "count": 3, "percentage": 37.5},
        {"value": "Software", "count": 3, "percentage": 37.5},
        {"value": "Services", "count": 2, "percentage": 25.0},
    ]

    # TC-08: Grouped sum (East=300, South=280, North=240, grand_total=820)
    agent_grp, models_grp = _agent_for_tool(
        "get_grouped_sum", {"group_by_column": "region", "value_column": "revenue"}
    )
    app.state.agent_factory = lambda: agent_grp
    r8 = client.post("/api/chat", json={"session_id": sid, "question": "Total revenue by region?"})
    assert r8.status_code == 200
    grp_res = models_grp.last_tool_response["result"]
    assert grp_res["grand_total"] == pytest.approx(820.0)
    assert grp_res["groups"] == [
        {"group": "East", "sum": 300.0, "row_count": 2},
        {"group": "South", "sum": 280.0, "row_count": 2},
        {"group": "North", "sum": 240.0, "row_count": 2},
    ]
    assert grp_res["excluded_null_group_rows"] == 1
    assert grp_res["excluded_null_value_rows"] == 1

    # TC-09: Nonexistent column -> controlled validation error, no fabricated result
    agent_bad, models_bad = _agent_for_tool("get_numeric_summary", {"column": "profit"})
    app.state.agent_factory = lambda: agent_bad
    r9 = client.post("/api/chat", json={"session_id": sid, "question": "What is average profit?"})
    assert r9.status_code == 200
    assert models_bad.last_tool_response["ok"] is False
    assert "does not exist" in r9.json()["answer"]
    assert r9.json()["tool_summary"][0]["status"] == "error"


def test_tc10_tc11_tc12_validation_expired_session_and_model_failures() -> None:
    store = InMemorySessionStore()
    app = create_app(session_store=store, require_auth=False)
    client = TestClient(app)

    sid = client.post(
        "/api/upload",
        files={"file": ("sample_sales.csv", SAMPLE_CSV_PATH.read_bytes(), "text/csv")},
    ).json()["session_id"]

    # TC-10: Empty question -> HTTP 400
    r10 = client.post("/api/chat", json={"session_id": sid, "question": ""})
    assert r10.status_code == 400
    assert r10.json()["error"]["code"] == "INVALID_QUESTION"

    # TC-12: Gemini unavailable / rate limit / timeout -> controlled errors & backend stays healthy
    for exc_obj, expected_status in [
        (AgentConfigurationError("Gemini unavailable"), 503),
        (AgentRateLimitError("Rate limited"), 429),
        (AgentTimeoutError("Request timed out"), 504),
    ]:
        app.state.agent_factory = lambda e=exc_obj: (_ for _ in ()).throw(e)
        r12 = client.post("/api/chat", json={"session_id": sid, "question": "How many rows?"})
        assert r12.status_code == expected_status
        assert "ACCEPTANCE_SECRET_KEY" not in r12.text
        assert client.get("/").status_code == 200

    # TC-11: Expired session (simulated restart via store.clear()) -> HTTP 404
    store.clear()
    assert client.get(f"/api/dataset/{sid}").status_code == 404
    assert client.post("/api/chat", json={"session_id": sid, "question": "How many rows?"}).status_code == 404
