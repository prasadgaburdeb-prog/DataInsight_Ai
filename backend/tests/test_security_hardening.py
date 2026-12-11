"""Tests for Group A security hardening (SRS Section 7 & Phase 6 Deployment Gate)."""

from __future__ import annotations

import logging
from pathlib import Path
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from app.agents.data_agent import AgentResponse
from app.core.config import SecurityConfig, get_security_config
from app.core.logging_config import (
    REDACTED,
    SecretRedactingFilter,
    install_log_redaction,
    redact_sensitive_text,
)
from app.main import create_app
from app.services.rate_limit import SlidingWindowRateLimiter


SAMPLE_CSV = b"category,amount\nA,10\nB,20\n"


class _FakeAgent:
    def analyze(self, *, df, question, overview):
        return AgentResponse(
            answer=f"Processed {len(df)} rows for: {question}",
            tool_summary=[],
            charts=[],
        )


def _make_app(
    tmp_path: Path,
    *,
    security_config: SecurityConfig | None = None,
    admin_usernames: list[str] | None = None,
):
    db_path = tmp_path / "test_security.db"
    storage_dir = tmp_path / "sessions"
    return create_app(
        database_url=f"sqlite:///{db_path.as_posix()}",
        storage_dir=storage_dir,
        require_auth=True,
        admin_usernames=admin_usernames or ["adminuser"],
        agent_factory=_FakeAgent,
        security_config=security_config,
    )


def _register_and_headers(client: TestClient, username: str, password: str = "StrongPass123!") -> dict[str, str]:
    resp = client.post(
        "/api/auth/register",
        json={"username": username, "password": password},
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _upload_csv(client: TestClient, headers: dict[str, str], filename: str = "sample.csv") -> str:
    resp = client.post(
        "/api/upload",
        headers=headers,
        files={"file": (filename, SAMPLE_CSV, "text/csv")},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["session_id"]


# ---------------------------------------------------------------------------
# 1. SlidingWindowRateLimiter unit tests
# ---------------------------------------------------------------------------


def test_sliding_window_rate_limiter_allows_blocks_and_expires():
    now = [100.0]
    limiter = SlidingWindowRateLimiter(clock=lambda: now[0])

    assert limiter.check_and_record("chat", "user:1", limit=2, window_seconds=60) is None
    now[0] = 110.0
    assert limiter.check_and_record("chat", "user:1", limit=2, window_seconds=60) is None

    # 3rd request within 60s window is blocked; oldest was at t=100, so retry_after = 50s
    retry_after = limiter.check_and_record("chat", "user:1", limit=2, window_seconds=60)
    assert retry_after == 50

    # Advance past oldest timestamp (t=160.5) -> allowed again
    now[0] = 160.5
    assert limiter.check_and_record("chat", "user:1", limit=2, window_seconds=60) is None


# ---------------------------------------------------------------------------
# 2. API rate limiting across auth, upload, chat, export + per-user isolation
# ---------------------------------------------------------------------------


def test_rate_limit_auth_bucket_returns_429_retry_after_and_audits(tmp_path: Path):
    app = _make_app(
        tmp_path,
        security_config=SecurityConfig(rate_limit_auth_per_min=2),
        admin_usernames=["adminuser"],
    )
    with TestClient(app) as client:
        admin_headers = _register_and_headers(client, "adminuser")

        # 2nd auth call (login) succeeds
        login_ok = client.post(
            "/api/auth/login",
            json={"username": "adminuser", "password": "StrongPass123!"},
        )
        assert login_ok.status_code == 200

        # 3rd auth call exceeds limit of 2/min
        blocked = client.post(
            "/api/auth/login",
            json={"username": "adminuser", "password": "StrongPass123!"},
        )
        assert blocked.status_code == 429
        assert blocked.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED"
        assert int(blocked.headers["Retry-After"]) >= 1

        # Verify audit log recorded rate_limit_exceeded
        audit_resp = client.get("/api/admin/audit-logs", headers=admin_headers)
        assert audit_resp.status_code == 200
        actions = [entry["action"] for entry in audit_resp.json()["logs"]]
        assert "rate_limit_exceeded" in actions


def test_rate_limit_upload_chat_export_and_per_user_isolation(tmp_path: Path):
    app = _make_app(
        tmp_path,
        security_config=SecurityConfig(
            rate_limit_auth_per_min=20,
            rate_limit_upload_per_hour=1,
            rate_limit_chat_per_min=1,
            rate_limit_export_per_min=2,
        ),
    )
    with TestClient(app) as client:
        headers_a = _register_and_headers(client, "user_alpha")
        headers_b = _register_and_headers(client, "user_beta")

        # Upload bucket: User A succeeds once, then gets 429; User B is unaffected
        sid_a = _upload_csv(client, headers_a)
        upload_blocked = client.post(
            "/api/upload",
            headers=headers_a,
            files={"file": ("second.csv", SAMPLE_CSV, "text/csv")},
        )
        assert upload_blocked.status_code == 429
        assert upload_blocked.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED"
        assert int(upload_blocked.headers["Retry-After"]) >= 1

        sid_b = _upload_csv(client, headers_b)
        assert sid_b != sid_a

        # Chat bucket: User A succeeds once, then gets 429; User B is unaffected
        chat_ok = client.post(
            "/api/chat",
            headers=headers_a,
            json={"session_id": sid_a, "question": "Summarize amount"},
        )
        assert chat_ok.status_code == 200

        chat_blocked = client.post(
            "/api/chat",
            headers=headers_a,
            json={"session_id": sid_a, "question": "Another question"},
        )
        assert chat_blocked.status_code == 429
        assert chat_blocked.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED"
        assert int(chat_blocked.headers["Retry-After"]) >= 1

        chat_b_ok = client.post(
            "/api/chat",
            headers=headers_b,
            json={"session_id": sid_b, "question": "Summarize amount"},
        )
        assert chat_b_ok.status_code == 200

        # Export bucket (shared across CSV/XLSX export and PDF report): limit=2
        exp_csv = client.get(f"/api/dataset/{sid_a}/export?format=csv", headers=headers_a)
        assert exp_csv.status_code == 200
        exp_pdf = client.post(
            f"/api/dataset/{sid_a}/report/pdf",
            headers=headers_a,
            json={"messages": [], "chart_images": []},
        )
        assert exp_pdf.status_code == 200

        exp_blocked = client.get(f"/api/dataset/{sid_a}/export?format=csv", headers=headers_a)
        assert exp_blocked.status_code == 429
        assert exp_blocked.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED"
        assert int(exp_blocked.headers["Retry-After"]) >= 1

        # User B export still allowed
        exp_b_ok = client.get(f"/api/dataset/{sid_b}/export?format=csv", headers=headers_b)
        assert exp_b_ok.status_code == 200

        # User A's own audit logs include rate_limit_exceeded events
        audit_a = client.get("/api/audit-logs", headers=headers_a)
        assert audit_a.status_code == 200
        rate_limit_entries = [
            entry for entry in audit_a.json()["logs"] if entry["action"] == "rate_limit_exceeded"
        ]
        assert len(rate_limit_entries) >= 3


# ---------------------------------------------------------------------------
# 3. HTTP security headers & CORS Expose-Headers
# ---------------------------------------------------------------------------


def test_security_headers_default_and_hsts_enabled(tmp_path: Path):
    app_no_hsts = _make_app(tmp_path / "no_hsts", security_config=SecurityConfig(enable_hsts=False))
    with TestClient(app_no_hsts) as client:
        resp = client.get("/", headers={"Origin": "http://localhost:5173"})
        assert resp.status_code == 200
        assert resp.headers["X-Content-Type-Options"] == "nosniff"
        assert resp.headers["X-Frame-Options"] == "DENY"
        assert resp.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
        assert resp.headers["Permissions-Policy"] == "camera=(), microphone=(), geolocation=()"
        assert "Strict-Transport-Security" not in resp.headers
        exposed = resp.headers.get("Access-Control-Expose-Headers", "")
        assert "Content-Disposition" in exposed
        assert "Retry-After" in exposed

    app_hsts = _make_app(tmp_path / "with_hsts", security_config=SecurityConfig(enable_hsts=True))
    with TestClient(app_hsts) as client:
        resp = client.get("/")
        assert resp.status_code == 200
        assert resp.headers["Strict-Transport-Security"] == "max-age=31536000; includeSubDomains"


# ---------------------------------------------------------------------------
# 4. Log redaction (SecretRedactingFilter & redact_sensitive_text)
# ---------------------------------------------------------------------------


def test_log_redaction_scrubs_secrets_and_is_idempotent(monkeypatch):
    live_key = "live-secret-gemini-value-987654"
    monkeypatch.setenv("GEMINI_API_KEY", live_key)

    raw = (
        "Authorization: Bearer tok_secret_abc123 "
        "key=AIzaSyDummyKey1234567890 "
        "GEMINI_API_KEY=plain_key_xyz "
        "password=SuperSecretPassword! "
        "access_token=tok_xyz_999 "
        f"raw_env={live_key}"
    )
    redacted = redact_sensitive_text(raw)
    assert "tok_secret_abc123" not in redacted
    assert "AIzaSyDummyKey1234567890" not in redacted
    assert "plain_key_xyz" not in redacted
    assert "SuperSecretPassword!" not in redacted
    assert "tok_xyz_999" not in redacted
    assert live_key not in redacted
    assert f"Bearer {REDACTED}" in redacted

    # Test SecretRedactingFilter with formatted args
    filt = SecretRedactingFilter()
    record = logging.LogRecord(
        name="test.redaction",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Failed auth with %s and password=%s",
        args=("Bearer my_secret_token", "hunter2"),
        exc_info=None,
    )
    assert filt.filter(record) is True
    rendered = record.getMessage()
    assert "my_secret_token" not in rendered
    assert "hunter2" not in rendered
    assert REDACTED in rendered

    # Idempotency of install_log_redaction()
    install_log_redaction()
    install_log_redaction()
    root_filters = [f for f in logging.getLogger().filters if isinstance(f, SecretRedactingFilter)]
    assert len(root_filters) == 1


# ---------------------------------------------------------------------------
# 5. Deep readiness probe (/health/ready)
# ---------------------------------------------------------------------------


def test_health_ready_healthy_and_degraded_db(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSyTestReadinessKey1234567")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-2.5-flash")

    app = _make_app(tmp_path)
    with TestClient(app) as client:
        ok_resp = client.get("/health/ready")
        assert ok_resp.status_code == 200
        body = ok_resp.json()
        assert body["status"] == "ok"
        assert body["checks"]["database"] == "ok"
        assert body["checks"]["storage"] == "ok"
        assert body["checks"]["gemini_configured"] is True
        # Never expose the raw key in readiness response
        assert "AIzaSyTestReadinessKey1234567" not in ok_resp.text

        # Simulate DB failure -> 503 degraded
        broken_engine = MagicMock()
        broken_engine.connect.side_effect = RuntimeError("DB unreachable")
        app.state.db_engine = broken_engine

        degraded_resp = client.get("/health/ready")
        assert degraded_resp.status_code == 503
        degraded_body = degraded_resp.json()
        assert degraded_body["status"] == "degraded"
        assert degraded_body["checks"]["database"] == "error"


# ---------------------------------------------------------------------------
# 6. Lifespan background retention sweeper & SecurityConfig env parsing
# ---------------------------------------------------------------------------


def test_lifespan_retention_sweeper_starts_and_cancels_cleanly(tmp_path: Path):
    app = _make_app(
        tmp_path,
        security_config=SecurityConfig(retention_sweep_interval_minutes=1),
    )
    with TestClient(app) as client:
        resp = client.get("/")
        assert resp.status_code == 200
        task = getattr(app.state, "retention_sweeper_task", None)
        assert task is not None
        assert not task.done()

    assert task.done()
    assert task.cancelled()


def test_get_security_config_reads_env(monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "false")
    monkeypatch.setenv("RATE_LIMIT_AUTH_PER_MIN", "5")
    monkeypatch.setenv("RATE_LIMIT_UPLOAD_PER_HOUR", "12")
    monkeypatch.setenv("RATE_LIMIT_CHAT_PER_MIN", "8")
    monkeypatch.setenv("RATE_LIMIT_EXPORT_PER_MIN", "4")
    monkeypatch.setenv("ENABLE_HSTS", "true")
    monkeypatch.setenv("RETENTION_SWEEP_INTERVAL_MINUTES", "30")

    cfg = get_security_config()
    assert cfg.rate_limit_enabled is False
    assert cfg.rate_limit_auth_per_min == 5
    assert cfg.rate_limit_upload_per_hour == 12
    assert cfg.rate_limit_chat_per_min == 8
    assert cfg.rate_limit_export_per_min == 4
    assert cfg.enable_hsts is True
    assert cfg.retention_sweep_interval_minutes == 30
