"""Automated FastAPI endpoint tests covering the MVP API contract and SRS TC-01..TC-12."""

from __future__ import annotations

import io
from types import SimpleNamespace
from typing import Any

import openpyxl
import pytest
from fastapi.testclient import TestClient
from google.genai import types

from app.agents.data_agent import (
    MAX_QUESTION_LENGTH,
    AgentConfigurationError,
    AgentRateLimitError,
    AgentTimeoutError,
    DataAnalysisAgent,
)
from app.core.config import AnalyticsLimits, GeminiConfig
from app.main import create_app
from app.services.session_store import InMemorySessionStore


def _make_xlsx_bytes(rows: list[list[object]]) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def _make_fake_agent(responses: list[Any]) -> DataAnalysisAgent:
    class _FakeModels:
        def __init__(self, items: list[Any]) -> None:
            self._items = list(items)

        def generate_content(self, **_kwargs: Any) -> Any:
            item = self._items.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

    class _FakeClient:
        def __init__(self, items: list[Any]) -> None:
            self.models = _FakeModels(items)

    cfg = GeminiConfig(
        api_key="API_SECRET_SHOULD_NEVER_LEAK",
        model="gemini-test-model",
        max_tool_calls=5,
        timeout_seconds=15,
    )
    return DataAnalysisAgent(config=cfg, client=_FakeClient(responses))


def _fc_turn(name: str, args: dict[str, Any]) -> SimpleNamespace:
    part = types.Part.from_function_call(name=name, args=args)
    return SimpleNamespace(candidates=[SimpleNamespace(content=types.Content(role="model", parts=[part]))], text=None)


def _text_turn(text: str) -> SimpleNamespace:
    part = types.Part.from_text(text=text)
    return SimpleNamespace(candidates=[SimpleNamespace(content=types.Content(role="model", parts=[part]))], text=text)


def test_health_endpoint() -> None:
    app = create_app(session_store=InMemorySessionStore(), require_auth=False)
    client = TestClient(app)

    resp = client.get("/")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_upload_valid_csv_and_fetch_dataset_profile() -> None:
    app = create_app(session_store=InMemorySessionStore(), require_auth=False)
    client = TestClient(app)

    csv_bytes = b"region,revenue\nNorth,100\nSouth,200\nNorth,100\n"
    # Send path-like filename and generic MIME type; server must sanitize name and inspect content
    resp = client.post(
        "/api/upload",
        files={"file": ("C:\\fakepath\\sales.csv", csv_bytes, "application/octet-stream")},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["filename"] == "sales.csv"
    assert isinstance(body["session_id"], str) and len(body["session_id"]) >= 16
    assert body["overview"]["row_count"] == 3
    assert body["overview"]["column_count"] == 2
    assert body["overview"]["duplicate_row_count"] == 1

    # Fetch profile by session_id
    profile_resp = client.get(f"/api/dataset/{body['session_id']}")
    assert profile_resp.status_code == 200
    assert profile_resp.json() == body["overview"]


def test_upload_valid_xlsx() -> None:
    app = create_app(session_store=InMemorySessionStore(), require_auth=False)
    client = TestClient(app)

    xlsx_bytes = _make_xlsx_bytes([["region", "revenue"], ["North", 10], ["South", 20]])
    resp = client.post(
        "/api/upload",
        files={"file": ("quarterly.xlsx", xlsx_bytes, "application/octet-stream")},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["filename"] == "quarterly.xlsx"
    assert body["overview"]["row_count"] == 2
    assert body["overview"]["columns"] == ["region", "revenue"]


def test_upload_error_codes_400_and_413() -> None:
    limits = AnalyticsLimits(max_upload_size_mb=1, max_rows=5, max_columns=3)
    app = create_app(analytics_limits=limits, session_store=InMemorySessionStore(), require_auth=False)
    client = TestClient(app)

    # TC-03: Unsupported extension -> 400
    resp_ext = client.post(
        "/api/upload",
        files={"file": ("notes.txt", b"hello", "text/plain")},
    )
    assert resp_ext.status_code == 400
    assert resp_ext.json()["error"]["code"] == "UNSUPPORTED_FILE"

    # TC-04: Oversized file -> 413
    oversized = b"a,b\n" + (b"1,2\n" * 300_000)
    resp_big = client.post(
        "/api/upload",
        files={"file": ("huge.csv", oversized, "text/csv")},
    )
    assert resp_big.status_code == 413
    assert resp_big.json()["error"]["code"] == "FILE_TOO_LARGE"

    # Empty file -> 400
    resp_empty = client.post(
        "/api/upload",
        files={"file": ("empty.csv", b"", "text/csv")},
    )
    assert resp_empty.status_code == 400
    assert resp_empty.json()["error"]["code"] == "MALFORMED_FILE"

    # Duplicate headers -> 400
    resp_dup = client.post(
        "/api/upload",
        files={"file": ("dup.csv", b"a,a\n1,2\n", "text/csv")},
    )
    assert resp_dup.status_code == 400
    assert resp_dup.json()["error"]["code"] == "DUPLICATE_HEADERS"


def test_unknown_session_returns_404_without_disclosing_details() -> None:
    app = create_app(session_store=InMemorySessionStore(), require_auth=False)
    client = TestClient(app)

    resp_get = client.get("/api/dataset/nonexistent-session-id")
    assert resp_get.status_code == 404
    assert resp_get.json()["error"]["code"] == "SESSION_NOT_FOUND"

    resp_chat = client.post(
        "/api/chat",
        json={"session_id": "nonexistent-session-id", "question": "How many rows?"},
    )
    assert resp_chat.status_code == 404
    assert resp_chat.json()["error"]["code"] == "SESSION_NOT_FOUND"


def test_chat_success_grounded_tool_flow() -> None:
    agent = _make_fake_agent(
        [
            _fc_turn("get_numeric_summary", {"column": "revenue"}),
            _text_turn("The average revenue is 150.0 across 2 rows."),
        ]
    )
    app = create_app(agent_factory=lambda: agent, session_store=InMemorySessionStore(), require_auth=False)
    client = TestClient(app)

    up = client.post(
        "/api/upload",
        files={"file": ("sales.csv", b"region,revenue\nNorth,100\nSouth,200\n", "text/csv")},
    )
    session_id = up.json()["session_id"]

    chat = client.post(
        "/api/chat",
        json={"session_id": session_id, "question": "What is the average revenue?"},
    )
    assert chat.status_code == 200
    body = chat.json()
    assert body["answer"] == "The average revenue is 150.0 across 2 rows."
    assert body["tool_summary"] == [
        {
            "tool": "get_numeric_summary",
            "args": {"column": "revenue"},
            "status": "ok",
            "error_code": None,
        }
    ]
    assert "API_SECRET_SHOULD_NEVER_LEAK" not in chat.text


def test_chat_validation_errors_return_400() -> None:
    app = create_app(session_store=InMemorySessionStore(), require_auth=False)
    client = TestClient(app)

    up = client.post(
        "/api/upload",
        files={"file": ("sales.csv", b"a,b\n1,2\n", "text/csv")},
    )
    session_id = up.json()["session_id"]

    # TC-10: empty question -> 400
    resp_empty = client.post(
        "/api/chat",
        json={"session_id": session_id, "question": "   "},
    )
    assert resp_empty.status_code == 400
    assert resp_empty.json()["error"]["code"] == "INVALID_QUESTION"

    # Over-length question -> 400
    resp_long = client.post(
        "/api/chat",
        json={"session_id": session_id, "question": "a" * (MAX_QUESTION_LENGTH + 1)},
    )
    assert resp_long.status_code == 400
    assert resp_long.json()["error"]["code"] == "INVALID_QUESTION"

    # Missing required JSON field -> 400 (not unhandled 422)
    resp_missing = client.post("/api/chat", json={"session_id": session_id})
    assert resp_missing.status_code == 400
    assert resp_missing.json()["error"]["code"] == "VALIDATION_ERROR"


@pytest.mark.parametrize(
    ("exc_factory", "expected_status", "expected_code"),
    [
        (lambda: AgentRateLimitError("Rate limited."), 429, "GEMINI_RATE_LIMIT"),
        (lambda: AgentTimeoutError("Timed out."), 504, "GEMINI_TIMEOUT"),
        (lambda: AgentConfigurationError("Not configured."), 503, "AGENT_NOT_CONFIGURED"),
    ],
)
def test_chat_gemini_failures_return_controlled_errors_and_backend_stays_up(
    exc_factory: Any,
    expected_status: int,
    expected_code: str,
) -> None:
    def _failing_factory() -> Any:
        raise exc_factory()

    app = create_app(agent_factory=_failing_factory, session_store=InMemorySessionStore(), require_auth=False)
    client = TestClient(app)

    up = client.post(
        "/api/upload",
        files={"file": ("sales.csv", b"a,b\n1,2\n", "text/csv")},
    )
    session_id = up.json()["session_id"]

    resp = client.post(
        "/api/chat",
        json={"session_id": session_id, "question": "How many rows?"},
    )
    assert resp.status_code == expected_status
    assert resp.json()["error"]["code"] == expected_code

    # TC-12: Backend remains available
    assert client.get("/").status_code == 200


def test_unexpected_exception_returns_generic_500_without_leaking_internals() -> None:
    def _crashing_factory() -> Any:
        raise RuntimeError("C:\\secret\\internal\\path API_SECRET_SHOULD_NEVER_LEAK")

    app = create_app(agent_factory=_crashing_factory, session_store=InMemorySessionStore(), require_auth=False)
    client = TestClient(app, raise_server_exceptions=False)

    up = client.post(
        "/api/upload",
        files={"file": ("sales.csv", b"a,b\n1,2\n", "text/csv")},
    )
    session_id = up.json()["session_id"]

    resp = client.post(
        "/api/chat",
        json={"session_id": session_id, "question": "How many rows?"},
    )
    assert resp.status_code == 500
    body = resp.json()
    assert body["error"]["code"] == "INTERNAL_SERVER_ERROR"
    assert "API_SECRET_SHOULD_NEVER_LEAK" not in resp.text
    assert "C:\\secret" not in resp.text


def test_cors_explicit_origins_and_wildcard_rejection() -> None:
    with pytest.raises(ValueError, match="Wildcard"):
        create_app(cors_origins=["*"], session_store=InMemorySessionStore(), require_auth=False)

    app = create_app(cors_origins=["http://localhost:5173"], session_store=InMemorySessionStore(), require_auth=False)
    client = TestClient(app)

    allowed = client.options(
        "/api/upload",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert allowed.headers.get("access-control-allow-origin") == "http://localhost:5173"

    blocked = client.options(
        "/api/upload",
        headers={
            "Origin": "https://untrusted.example",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert "access-control-allow-origin" not in blocked.headers


def test_chat_returns_validated_plotly_charts_when_tool_invoked() -> None:
    agent = _make_fake_agent(
        [
            _fc_turn("generate_chart", {"chart_type": "bar", "x_column": "region", "y_column": "revenue"}),
            _text_turn("Rendered a bar chart of total revenue by region."),
        ]
    )
    app = create_app(agent_factory=lambda: agent, session_store=InMemorySessionStore(), require_auth=False)
    client = TestClient(app)

    up = client.post(
        "/api/upload",
        files={"file": ("sales.csv", b"region,revenue\nNorth,100\nSouth,200\n", "text/csv")},
    )
    session_id = up.json()["session_id"]

    chat = client.post(
        "/api/chat",
        json={"session_id": session_id, "question": "Plot revenue by region"},
    )
    assert chat.status_code == 200
    body = chat.json()
    assert len(body["charts"]) == 1
    assert body["charts"][0]["chart_type"] == "bar"
    assert body["charts"][0]["data"][0]["x"] == ["South", "North"]
    assert body["charts"][0]["data"][0]["y"] == [200.0, 100.0]

