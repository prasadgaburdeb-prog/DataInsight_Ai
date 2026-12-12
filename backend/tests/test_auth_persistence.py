"""Tests for Phase 6D authentication, per-user ownership, SQLite persistence, audit logs & retention."""

from __future__ import annotations

from datetime import timedelta
import json
import math
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from app.core.config import SecurityConfig
from app.main import create_app
from app.services.database import DatasetSessionRecord, init_db, utc_now
from app.services.session_store import (
    deserialize_dataframe_from_json,
    serialize_dataframe_to_json,
)

SAMPLE_CSV = (
    b"region,category,revenue,units\n"
    b"North,Hardware,100,2\n"
    b"South,Software,200,4\n"
    b"North,Hardware,100,2\n"
    b"East,Services,,3\n"
)


class _StubAgent:
    def analyze(self, df: pd.DataFrame, question: str, overview: dict[str, Any]) -> Any:
        return SimpleNamespace(
            answer=f"Dataset has {len(df)} rows.",
            tool_summary=[{"tool": "get_dataset_overview", "args": {}, "status": "ok", "error_code": None}],
            charts=[],
        )


def _make_persistent_app(tmp_path: Path, **kwargs: Any) -> Any:
    db_path = tmp_path / "test_datainsight.db"
    storage_dir = tmp_path / "sessions"
    return create_app(
        database_url=f"sqlite:///{db_path.as_posix()}",
        storage_dir=storage_dir,
        agent_factory=lambda: _StubAgent(),
        **kwargs,
    )


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _register(client: TestClient, username: str, password: str = "StrongPass123!") -> tuple[dict[str, Any], str]:
    resp = client.post("/api/auth/register", json={"username": username, "password": password})
    assert resp.status_code == 201, resp.text
    body = resp.json()
    return body["user"], body["access_token"]


def _upload(client: TestClient, token: str, filename: str = "sales.csv", content: bytes = SAMPLE_CSV) -> str:
    resp = client.post(
        "/api/upload",
        headers=_auth_header(token),
        files={"file": (filename, content, "text/csv")},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["session_id"]


# ---------------------------------------------------------------------------
# 1. Authentication lifecycle
# ---------------------------------------------------------------------------


def test_auth_register_login_me_logout_and_validation(tmp_path: Path) -> None:
    app = _make_persistent_app(tmp_path)
    try:
        client = TestClient(app)

        # Weak password -> 400
        weak_resp = client.post("/api/auth/register", json={"username": "alice", "password": "short"})
        assert weak_resp.status_code == 400
        assert weak_resp.json()["error"]["code"] == "INVALID_PASSWORD"

        # Invalid username -> 400
        bad_user_resp = client.post("/api/auth/register", json={"username": "a!", "password": "StrongPass123!"})
        assert bad_user_resp.status_code == 400
        assert bad_user_resp.json()["error"]["code"] == "INVALID_USERNAME"

        # Valid register -> 201
        reg = client.post("/api/auth/register", json={"username": "alice", "password": "StrongPass123!"})
        assert reg.status_code == 201
        reg_body = reg.json()
        assert reg_body["token_type"] == "bearer"
        assert reg_body["user"]["username"] == "alice"
        assert isinstance(reg_body["user"]["id"], int)
        token1 = reg_body["access_token"]
        assert len(token1) >= 24

        # Duplicate username (including different case) -> 409 USERNAME_TAKEN
        dup = client.post("/api/auth/register", json={"username": "Alice", "password": "AnotherPass123!"})
        assert dup.status_code == 409
        assert dup.json()["error"]["code"] == "USERNAME_TAKEN"

        # /api/auth/me with valid token -> 200
        me = client.get("/api/auth/me", headers=_auth_header(token1))
        assert me.status_code == 200
        assert me.json() == reg_body["user"]

        # Wrong password login -> 401 INVALID_CREDENTIALS
        bad_login = client.post("/api/auth/login", json={"username": "alice", "password": "WrongPassword!"})
        assert bad_login.status_code == 401
        assert bad_login.json()["error"]["code"] == "INVALID_CREDENTIALS"

        # Valid login -> 200 with new token
        good_login = client.post("/api/auth/login", json={"username": "alice", "password": "StrongPass123!"})
        assert good_login.status_code == 200
        token2 = good_login.json()["access_token"]
        assert token2 != token1

        # Logout revokes token1, while token2 remains valid
        out = client.post("/api/auth/logout", headers=_auth_header(token1))
        assert out.status_code == 200
        assert out.json() == {"status": "ok"}

        revoked_me = client.get("/api/auth/me", headers=_auth_header(token1))
        assert revoked_me.status_code == 401
        assert revoked_me.json()["error"]["code"] == "AUTH_REQUIRED"

        still_valid_me = client.get("/api/auth/me", headers=_auth_header(token2))
        assert still_valid_me.status_code == 200
    finally:
        if app.state.db_engine is not None:
            app.state.db_engine.dispose()


# ---------------------------------------------------------------------------
# 2. Unauthenticated access -> 401 on protected routes
# ---------------------------------------------------------------------------


def test_unauthenticated_access_rejected_with_401(tmp_path: Path) -> None:
    app = _make_persistent_app(tmp_path)
    try:
        client = TestClient(app)

        # Health endpoint remains public
        assert client.get("/").status_code == 200

        protected_requests = [
            ("GET", "/api/auth/me", None),
            ("POST", "/api/auth/logout", None),
            ("GET", "/api/sessions", None),
            ("GET", "/api/audit-logs", None),
            ("GET", "/api/admin/audit-logs", None),
            ("GET", "/api/admin/users", None),
            ("POST", "/api/admin/purge-expired", None),
            ("GET", "/api/dataset/some-id", None),
            ("GET", "/api/dataset/some-id/export", None),
            ("DELETE", "/api/dataset/some-id", None),
            ("GET", "/api/dataset/some-id/quality", None),
            ("POST", "/api/dataset/some-id/cleaning/preview", {"operation": "drop_duplicates"}),
            ("POST", "/api/dataset/some-id/cleaning/apply", {"operation": "drop_duplicates"}),
            ("POST", "/api/dataset/some-id/cleaning/undo", None),
            ("POST", "/api/dataset/some-id/cleaning/reset", None),
            ("POST", "/api/dataset/some-id/report/pdf", {"messages": []}),
            ("POST", "/api/chat", {"session_id": "some-id", "question": "How many rows?"}),
        ]

        for method, path, payload in protected_requests:
            resp = client.request(method, path, json=payload) if payload is not None else client.request(method, path)
            assert resp.status_code == 401, f"{method} {path} returned {resp.status_code}"
            assert resp.json()["error"]["code"] == "AUTH_REQUIRED"

        upload_resp = client.post("/api/upload", files={"file": ("sales.csv", SAMPLE_CSV, "text/csv")})
        assert upload_resp.status_code == 401
        assert upload_resp.json()["error"]["code"] == "AUTH_REQUIRED"
    finally:
        if app.state.db_engine is not None:
            app.state.db_engine.dispose()


# ---------------------------------------------------------------------------
# 3. Cross-user isolation & ownership_denied audit logging
# ---------------------------------------------------------------------------


def test_cross_user_isolation_returns_404_and_logs_ownership_denied(tmp_path: Path) -> None:
    app = _make_persistent_app(tmp_path)
    try:
        client = TestClient(app)
        _user_a, token_a = _register(client, "user_alpha", "AlphaSecret99!")
        _user_b, token_b = _register(client, "user_beta", "BetaSecret99!")

        sid_a = _upload(client, token_a, filename="alpha_sales.csv")

        # User B does not see User A's session in /api/sessions
        sessions_b = client.get("/api/sessions", headers=_auth_header(token_b))
        assert sessions_b.status_code == 200
        assert sessions_b.json()["sessions"] == []

        # User B cannot view, chat, inspect quality, clean, export PDF, or delete User A's session
        forbidden_calls = [
            ("GET", f"/api/dataset/{sid_a}", None),
            ("GET", f"/api/dataset/{sid_a}/export", None),
            ("POST", "/api/chat", {"session_id": sid_a, "question": "How many rows?"}),
            ("GET", f"/api/dataset/{sid_a}/quality", None),
            ("POST", f"/api/dataset/{sid_a}/cleaning/preview", {"operation": "drop_duplicates"}),
            ("POST", f"/api/dataset/{sid_a}/cleaning/apply", {"operation": "drop_duplicates"}),
            ("POST", f"/api/dataset/{sid_a}/cleaning/undo", None),
            ("POST", f"/api/dataset/{sid_a}/cleaning/reset", None),
            ("POST", f"/api/dataset/{sid_a}/report/pdf", {"messages": []}),
            ("DELETE", f"/api/dataset/{sid_a}", None),
        ]

        for method, path, payload in forbidden_calls:
            resp = (
                client.request(method, path, headers=_auth_header(token_b), json=payload)
                if payload is not None
                else client.request(method, path, headers=_auth_header(token_b))
            )
            assert resp.status_code == 404, f"{method} {path} unexpectedly returned {resp.status_code}"
            assert resp.json()["error"]["code"] == "SESSION_NOT_FOUND"

        # User A's session is still completely intact
        assert client.get(f"/api/dataset/{sid_a}", headers=_auth_header(token_a)).status_code == 200

        # User B's audit logs record ownership_denied
        logs_b = client.get("/api/audit-logs", headers=_auth_header(token_b))
        assert logs_b.status_code == 200
        denied_entries = [entry for entry in logs_b.json()["logs"] if entry["action"] == "ownership_denied"]
        assert len(denied_entries) == len(forbidden_calls)
        assert all(entry["session_id"] == sid_a and entry["status"] == "denied" for entry in denied_entries)
    finally:
        if app.state.db_engine is not None:
            app.state.db_engine.dispose()


# ---------------------------------------------------------------------------
# 4. Persistence across simulated backend restart (dataset + cleaning + undo)
# ---------------------------------------------------------------------------


def test_persistence_across_backend_restart_preserves_versions_and_undo(tmp_path: Path) -> None:
    app1 = _make_persistent_app(tmp_path)
    try:
        client1 = TestClient(app1)
        _user, token = _register(client1, "analyst_one", "RestartPass123!")
        sid = _upload(client1, token, filename="quarterly.csv")

        # Apply v1: drop duplicates (4 rows -> 3 rows)
        r_v1 = client1.post(
            f"/api/dataset/{sid}/cleaning/apply",
            headers=_auth_header(token),
            json={"operation": "drop_duplicates"},
        )
        assert r_v1.status_code == 200
        assert r_v1.json()["overview"]["row_count"] == 3
        assert r_v1.json()["quality"]["version_number"] == 1

        # Apply v2: fill missing revenue with median (nulls -> 0)
        r_v2 = client1.post(
            f"/api/dataset/{sid}/cleaning/apply",
            headers=_auth_header(token),
            json={"operation": "fill_missing", "column": "revenue", "strategy": "median"},
        )
        assert r_v2.status_code == 200
        assert r_v2.json()["overview"]["null_counts"]["revenue"] == 0
        assert r_v2.json()["quality"]["version_number"] == 2
    finally:
        if app1.state.db_engine is not None:
            app1.state.db_engine.dispose()

    # Simulate backend restart: brand-new FastAPI app pointing to same SQLite DB & storage_dir
    app2 = _make_persistent_app(tmp_path)
    try:
        client2 = TestClient(app2)

        # Same Bearer token still authenticates
        me = client2.get("/api/auth/me", headers=_auth_header(token))
        assert me.status_code == 200
        assert me.json()["username"] == "analyst_one"

        # Session appears in /api/sessions at version 2
        sessions_resp = client2.get("/api/sessions", headers=_auth_header(token))
        assert sessions_resp.status_code == 200
        sessions = sessions_resp.json()["sessions"]
        assert len(sessions) == 1
        assert sessions[0]["session_id"] == sid
        assert sessions[0]["filename"] == "quarterly.csv"
        assert sessions[0]["version_number"] == 2
        assert sessions[0]["row_count"] == 3

        # Active dataset & quality state survived restart
        quality = client2.get(f"/api/dataset/{sid}/quality", headers=_auth_header(token)).json()
        assert quality["version_number"] == 2
        assert quality["can_undo"] is True
        assert len(quality["applied_steps"]) == 2

        # Undo v2 -> v1 works after restart
        undo1 = client2.post(f"/api/dataset/{sid}/cleaning/undo", headers=_auth_header(token))
        assert undo1.status_code == 200
        assert undo1.json()["quality"]["version_number"] == 1
        assert undo1.json()["overview"]["row_count"] == 3
        assert undo1.json()["overview"]["null_counts"]["revenue"] == 1

        # Undo v1 -> v0 (original) works after restart
        undo2 = client2.post(f"/api/dataset/{sid}/cleaning/undo", headers=_auth_header(token))
        assert undo2.status_code == 200
        assert undo2.json()["quality"]["version_number"] == 0
        assert undo2.json()["overview"]["row_count"] == 4
        assert undo2.json()["quality"]["can_undo"] is False
    finally:
        if app2.state.db_engine is not None:
            app2.state.db_engine.dispose()


# ---------------------------------------------------------------------------
# 5. Retention expiry, purge_expired_sessions() & DELETE disk cleanup
# ---------------------------------------------------------------------------


def test_delete_session_and_retention_expiry_cleanup_disk_files(tmp_path: Path) -> None:
    app = _make_persistent_app(tmp_path)
    try:
        client = TestClient(app)
        _user, token = _register(client, "retention_user", "RetentionPass123!")

        # Upload session 1 and verify JSON snapshot files exist on disk (never pickle)
        sid1 = _upload(client, token, filename="to_delete.csv")
        session_dir_1 = tmp_path / "sessions" / sid1
        assert session_dir_1.exists()
        json_files = list(session_dir_1.glob("*.json"))
        assert len(json_files) >= 1
        parsed_snapshot = json.loads(json_files[0].read_text(encoding="utf-8"))
        assert "dtypes" in parsed_snapshot and "data" in parsed_snapshot

        # DELETE /api/dataset/{session_id} removes DB record & disk directory
        del_resp = client.delete(f"/api/dataset/{sid1}", headers=_auth_header(token))
        assert del_resp.status_code == 200
        assert del_resp.json() == {"status": "deleted"}
        assert not session_dir_1.exists()
        assert client.get(f"/api/dataset/{sid1}", headers=_auth_header(token)).status_code == 404

        # Upload session 2 and expire it in SQLite
        sid2 = _upload(client, token, filename="to_expire.csv")
        session_dir_2 = tmp_path / "sessions" / sid2
        assert session_dir_2.exists()

        store = app.state.session_store
        with store._session_factory() as db:
            db.execute(
                update(DatasetSessionRecord)
                .where(DatasetSessionRecord.session_id == sid2)
                .values(expires_at=utc_now() - timedelta(hours=1))
            )
            db.commit()

        # Expired session is inaccessible and excluded from /api/sessions
        assert client.get(f"/api/dataset/{sid2}", headers=_auth_header(token)).status_code == 404
        assert client.get("/api/sessions", headers=_auth_header(token)).json()["sessions"] == []

        # purge_expired_sessions() deletes DB record and disk files
        purged = store.purge_expired_sessions()
        assert purged == 1
        assert not session_dir_2.exists()
    finally:
        if app.state.db_engine is not None:
            app.state.db_engine.dispose()


# ---------------------------------------------------------------------------
# 6. Audit logs isolation & secret hygiene
# ---------------------------------------------------------------------------


def test_audit_logs_scoped_to_caller_and_never_leak_secrets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret_api_key = "AIzaSySecretApiKeyNeverLog999"
    monkeypatch.setenv("GEMINI_API_KEY", secret_api_key)

    app = _make_persistent_app(tmp_path)
    try:
        client = TestClient(app)
        pw_a = "SuperSecretPasswordA!"
        pw_b = "SuperSecretPasswordB!"
        _user_a, token_a = _register(client, "audit_alice", pw_a)
        _user_b, token_b = _register(client, "audit_bob", pw_b)

        sid_a = _upload(
            client,
            token_a,
            filename="sensitive.csv",
            content=b"customer_secret,amount\nPRIVATE_ROW_VALUE_XYZ,42\n",
        )
        client.post(
            "/api/chat",
            headers=_auth_header(token_a),
            json={"session_id": sid_a, "question": "Summarize dataset"},
        )

        logs_a = client.get("/api/audit-logs", headers=_auth_header(token_a))
        assert logs_a.status_code == 200
        logs_a_text = logs_a.text
        actions_a = {item["action"] for item in logs_a.json()["logs"]}
        assert {"auth_register", "dataset_upload", "dataset_chat"}.issubset(actions_a)

        # Must never contain passwords, tokens, API keys, or raw dataset row values
        for forbidden in (pw_a, pw_b, token_a, token_b, secret_api_key, "PRIVATE_ROW_VALUE_XYZ"):
            assert forbidden not in logs_a_text

        # User B sees only their own audit logs, not User A's upload/chat
        logs_b = client.get("/api/audit-logs", headers=_auth_header(token_b))
        assert logs_b.status_code == 200
        actions_b = {item["action"] for item in logs_b.json()["logs"]}
        assert actions_b == {"auth_register"}
        assert sid_a not in logs_b.text
    finally:
        if app.state.db_engine is not None:
            app.state.db_engine.dispose()


# ---------------------------------------------------------------------------
# 7. Safe DataFrame JSON + dtype round-trip & CORS headers
# ---------------------------------------------------------------------------


def test_dataframe_json_serialization_preserves_dtypes_and_special_values() -> None:
    df = pd.DataFrame(
        {
            "int_col": pd.Series([1, 2, 3, 4], dtype="int64"),
            "float_col": pd.Series([1.5, float("nan"), float("inf"), float("-inf")], dtype="float64"),
            "bool_col": pd.Series([True, False, True, False], dtype="bool"),
            "str_col": pd.Series(["alpha", None, "gamma", "delta"], dtype="object"),
            "dt_col": pd.to_datetime(["2026-01-01", pd.NaT, "2026-03-15", "2026-06-30"]),
        }
    )

    raw_json = serialize_dataframe_to_json(df)
    # Must be strict valid JSON
    parsed = json.loads(raw_json)
    assert parsed["columns"] == ["int_col", "float_col", "bool_col", "str_col", "dt_col"]

    restored = deserialize_dataframe_from_json(raw_json)
    assert list(restored.columns) == list(df.columns)
    assert str(restored["int_col"].dtype) == "int64"
    assert str(restored["float_col"].dtype) == "float64"
    assert str(restored["bool_col"].dtype) == "bool"
    assert pd.api.types.is_datetime64_any_dtype(restored["dt_col"].dtype)

    assert restored["int_col"].tolist() == [1, 2, 3, 4]
    assert restored["float_col"].iloc[0] == 1.5
    assert math.isnan(restored["float_col"].iloc[1])
    assert math.isinf(restored["float_col"].iloc[2]) and restored["float_col"].iloc[2] > 0
    assert math.isinf(restored["float_col"].iloc[3]) and restored["float_col"].iloc[3] < 0
    assert restored["bool_col"].tolist() == [True, False, True, False]
    assert restored["str_col"].iloc[0] == "alpha"
    assert pd.isna(restored["str_col"].iloc[1])
    assert restored["dt_col"].iloc[0] == pd.Timestamp("2026-01-01")
    assert pd.isna(restored["dt_col"].iloc[1])


def test_cors_allows_delete_and_authorization_header(tmp_path: Path) -> None:
    app = _make_persistent_app(tmp_path, cors_origins=["http://localhost:5173"])
    try:
        client = TestClient(app)
        preflight = client.options(
            "/api/dataset/some-id",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "DELETE",
                "Access-Control-Request-Headers": "Authorization, Content-Type",
            },
        )
        assert preflight.status_code == 200
        assert preflight.headers.get("access-control-allow-origin") == "http://localhost:5173"
        assert "DELETE" in preflight.headers.get("access-control-allow-methods", "")
        assert "authorization" in preflight.headers.get("access-control-allow-headers", "").lower()
    finally:
        if app.state.db_engine is not None:
            app.state.db_engine.dispose()


# ---------------------------------------------------------------------------
# 8. Item 6: Admin role assignment, admin endpoints, 403 & SQLite migration
# ---------------------------------------------------------------------------


def test_admin_role_assignment_and_endpoints(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ADMIN_USERNAMES", "SuperAdmin, ops_lead ")
    app = _make_persistent_app(tmp_path)
    try:
        client = TestClient(app)

        # Normal user defaults to role="user"
        user_regular, token_regular = _register(client, "regular_jane", "RegularPass123!")
        assert user_regular["role"] == "user"
        me_regular = client.get("/api/auth/me", headers=_auth_header(token_regular))
        assert me_regular.status_code == 200
        assert me_regular.json()["role"] == "user"

        # Username matching ADMIN_USERNAMES (case-insensitive) gets role="admin"
        user_admin, token_admin = _register(client, "superadmin", "AdminPass123!")
        assert user_admin["role"] == "admin"
        me_admin = client.get("/api/auth/me", headers=_auth_header(token_admin))
        assert me_admin.status_code == 200
        assert me_admin.json()["role"] == "admin"

        # Non-admin receives 403 FORBIDDEN on all /api/admin/* endpoints and logs admin_access_denied
        for method, path in [
            ("GET", "/api/admin/audit-logs"),
            ("GET", "/api/admin/users"),
            ("POST", "/api/admin/purge-expired"),
        ]:
            resp = client.request(method, path, headers=_auth_header(token_regular))
            assert resp.status_code == 403, f"{method} {path} returned {resp.status_code}"
            assert resp.json()["error"]["code"] == "FORBIDDEN"

        regular_logs = client.get("/api/audit-logs", headers=_auth_header(token_regular)).json()["logs"]
        denied_admin_logs = [e for e in regular_logs if e["action"] == "admin_access_denied"]
        assert len(denied_admin_logs) == 3
        assert all(e["status"] == "denied" for e in denied_admin_logs)

        # Upload sessions for regular user (one active, one expired)
        sid_active = _upload(client, token_regular, filename="active.csv")
        sid_expired = _upload(client, token_regular, filename="expired.csv")
        assert sid_active != sid_expired

        store = app.state.session_store
        with store._session_factory() as db:
            db.execute(
                update(DatasetSessionRecord)
                .where(DatasetSessionRecord.session_id == sid_expired)
                .values(expires_at=utc_now() - timedelta(hours=2))
            )
            db.commit()

        # Admin GET /api/admin/audit-logs sees logs across all users with username
        adm_logs_resp = client.get("/api/admin/audit-logs", headers=_auth_header(token_admin))
        assert adm_logs_resp.status_code == 200
        adm_logs = adm_logs_resp.json()["logs"]
        usernames_seen = {entry["username"] for entry in adm_logs}
        assert {"regular_jane", "superadmin"}.issubset(usernames_seen)
        assert any(entry["action"] == "admin_access_denied" for entry in adm_logs)

        # Admin GET /api/admin/users sees both users with active session counts
        adm_users_resp = client.get("/api/admin/users", headers=_auth_header(token_admin))
        assert adm_users_resp.status_code == 200
        users_by_name = {u["username"]: u for u in adm_users_resp.json()["users"]}
        assert set(users_by_name.keys()) == {"regular_jane", "superadmin"}
        assert users_by_name["regular_jane"]["role"] == "user"
        assert users_by_name["regular_jane"]["session_count"] == 1
        assert users_by_name["superadmin"]["role"] == "admin"
        assert users_by_name["superadmin"]["session_count"] == 0

        # Admin POST /api/admin/purge-expired purges the expired session
        purge_resp = client.post("/api/admin/purge-expired", headers=_auth_header(token_admin))
        assert purge_resp.status_code == 200
        assert purge_resp.json() == {"purged_sessions": 1}
        assert not (tmp_path / "sessions" / sid_expired).exists()
        assert (tmp_path / "sessions" / sid_active).exists()
    finally:
        if app.state.db_engine is not None:
            app.state.db_engine.dispose()


def test_sqlite_role_column_migration_is_idempotent(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    # Create a pre-Item-6 users table without the 'role' column
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            CREATE TABLE users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username VARCHAR(64) NOT NULL UNIQUE,
                password_hash VARCHAR(256) NOT NULL,
                created_at DATETIME NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO users (username, password_hash, created_at) VALUES (?, ?, ?)",
            ("legacy_user", "pbkdf2_sha256$200000$00$00", "2026-01-01T00:00:00+00:00"),
        )
        conn.commit()
    finally:
        conn.close()

    db_url = f"sqlite:///{db_path.as_posix()}"
    engine1, _ = init_db(db_url)
    try:
        with engine1.connect() as c:
            cols = {row[1] for row in c.exec_driver_sql("PRAGMA table_info(users)").fetchall()}
            assert "role" in cols
            role_val = c.exec_driver_sql(
                "SELECT role FROM users WHERE username = 'legacy_user'"
            ).scalar_one()
            assert role_val == "user"
    finally:
        engine1.dispose()

    # Running init_db a second time must remain completely idempotent
    engine2, _ = init_db(db_url)
    engine2.dispose()


# ---------------------------------------------------------------------------
# 9. Production Readiness: HttpOnly cookie session lifecycle
# ---------------------------------------------------------------------------


def test_httponly_cookie_session_auth_and_logout_lifecycle(tmp_path: Path) -> None:
    app = _make_persistent_app(
        tmp_path / "http_dev",
        security_config=SecurityConfig(cookie_secure=False),
    )
    try:
        with TestClient(app) as client:
            # Register sets HttpOnly SameSite=Lax cookie (without Secure in HTTP dev mode)
            reg = client.post(
                "/api/auth/register",
                json={"username": "cookie_alice", "password": "StrongPass123!"},
            )
            assert reg.status_code == 201
            set_cookie = reg.headers.get("set-cookie", "")
            assert "datainsight_session=" in set_cookie
            assert "httponly" in set_cookie.lower()
            assert "samesite=lax" in set_cookie.lower()
            assert "path=/" in set_cookie.lower()
            assert "secure" not in set_cookie.lower()

            # Authenticate /api/auth/me using ONLY the HttpOnly cookie (no Authorization header)
            me = client.get("/api/auth/me")
            assert me.status_code == 200
            assert me.json()["username"] == "cookie_alice"

            # Protected upload, sessions list, and dataset profile work via cookie alone
            upload = client.post(
                "/api/upload",
                files={"file": ("cookie_sales.csv", SAMPLE_CSV, "text/csv")},
            )
            assert upload.status_code == 200
            sid = upload.json()["session_id"]

            sessions = client.get("/api/sessions")
            assert sessions.status_code == 200
            assert [s["session_id"] for s in sessions.json()["sessions"]] == [sid]

            profile = client.get(f"/api/dataset/{sid}")
            assert profile.status_code == 200
            assert profile.json()["row_count"] == 4

            # Logout via cookie revokes token and clears the session cookie
            logout = client.post("/api/auth/logout")
            assert logout.status_code == 200
            assert logout.json() == {"status": "ok"}
            clear_cookie = logout.headers.get("set-cookie", "")
            assert "datainsight_session=" in clear_cookie
            assert "max-age=0" in clear_cookie.lower()

            # Subsequent /api/auth/me fails with 401
            after_logout = client.get("/api/auth/me")
            assert after_logout.status_code == 401
            assert after_logout.json()["error"]["code"] == "AUTH_REQUIRED"

            # Login sets a fresh HttpOnly cookie and restores cookie-based auth
            login = client.post(
                "/api/auth/login",
                json={"username": "cookie_alice", "password": "StrongPass123!"},
            )
            assert login.status_code == 200
            login_cookie = login.headers.get("set-cookie", "")
            assert "datainsight_session=" in login_cookie
            assert "httponly" in login_cookie.lower()

            me_again = client.get("/api/auth/me")
            assert me_again.status_code == 200
            assert me_again.json()["username"] == "cookie_alice"
    finally:
        if app.state.db_engine is not None:
            app.state.db_engine.dispose()

    # Verify COOKIE_SECURE=True sets the Secure attribute on Set-Cookie
    app_secure = _make_persistent_app(
        tmp_path / "https_prod",
        security_config=SecurityConfig(cookie_secure=True),
    )
    try:
        with TestClient(app_secure) as secure_client:
            reg_sec = secure_client.post(
                "/api/auth/register",
                json={"username": "secure_bob", "password": "StrongPass123!"},
            )
            assert reg_sec.status_code == 201
            sec_cookie = reg_sec.headers.get("set-cookie", "")
            assert "datainsight_session=" in sec_cookie
            assert "httponly" in sec_cookie.lower()
            assert "secure" in sec_cookie.lower()
    finally:
        if app_secure.state.db_engine is not None:
            app_secure.state.db_engine.dispose()
