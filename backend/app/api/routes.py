"""FastAPI endpoints implementing the DataInsight AI API contract."""

from __future__ import annotations

import io
from pathlib import PurePosixPath
import re
import tempfile

import pandas as pd
from fastapi import APIRouter, Body, File, HTTPException, Query, Request, Response, UploadFile, status
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.agents.data_agent import MAX_QUESTION_LENGTH, AgentInputError
from app.analytics.cleaning import apply_cleaning, diagnose_dataset, preview_cleaning
from app.analytics.exceptions import FileTooLargeError, UnsupportedFileError
from app.analytics.loader import ALLOWED_EXTENSIONS, load_dataset
from app.analytics.profiling import build_dataset_overview
from app.analytics.report import MAX_CHAT_ENTRIES, generate_pdf_report
from app.core.config import AnalyticsLimits, SecurityConfig, get_gemini_config
from app.schemas.api import (
    AdminUserItem,
    AdminUserListResponse,
    AuditLogItem,
    AuditLogListResponse,
    AuthCredentialsRequest,
    AuthTokenResponse,
    AuthUserSchema,
    ChartSpecSchema,
    ChatRequest,
    ChatResponse,
    CleaningPreviewResponse,
    CleaningRequest,
    CleaningStateResponse,
    DataQualityResponse,
    DatasetOverviewSchema,
    HealthResponse,
    PurgeExpiredResponse,
    ReadinessResponse,
    ReportExportRequest,
    SessionListResponse,
    SessionSummaryItem,
    StatusResponse,
    ToolSummaryItem,
    UploadResponse,
)
from app.services.auth import (
    AdminForbiddenError,
    AuthenticationRequiredError,
    AuthService,
    AuthUser,
)
from app.services.rate_limit import (
    DatabaseRateLimiter,
    RateLimitExceededError,
    SlidingWindowRateLimiter,
)
from app.services.session_store import DatasetSession, InMemorySessionStore, PersistentSessionStore

router = APIRouter()

_READ_CHUNK_BYTES = 64 * 1024
SESSION_COOKIE_NAME = "datainsight_session"


def _sanitize_filename(raw_filename: str | None) -> str:
    """Extract only the safe basename from a browser-supplied filename."""
    if not raw_filename:
        return ""
    normalized = raw_filename.replace("\\", "/").strip()
    return PurePosixPath(normalized).name.strip()


def _safe_report_stem(filename: str) -> str:
    """Derive a strictly alphanumeric/_/- filename stem for Content-Disposition."""
    raw_stem = PurePosixPath(filename).stem if filename else ""
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", raw_stem).strip("_-")
    if not cleaned:
        return "dataset"
    return cleaned[:80]


async def _read_bounded_upload(upload: UploadFile, max_bytes: int, max_mb: int) -> bytes:
    """Read an uploaded file in chunks and abort immediately if it exceeds max_bytes."""
    chunks: list[bytes] = []
    total_bytes = 0
    try:
        while True:
            chunk = await upload.read(_READ_CHUNK_BYTES)
            if not chunk:
                break
            total_bytes += len(chunk)
            if total_bytes > max_bytes:
                raise FileTooLargeError(
                    f"Uploaded file exceeds the maximum allowed size of {max_mb} MB."
                )
            chunks.append(chunk)
    finally:
        await upload.close()
    return b"".join(chunks)


def _get_store(request: Request) -> InMemorySessionStore | PersistentSessionStore:
    return request.app.state.session_store


def _get_limits(request: Request) -> AnalyticsLimits:
    return request.app.state.analytics_limits


def _get_auth_service(request: Request) -> AuthService | None:
    return getattr(request.app.state, "auth_service", None)


def _get_client_ip(request: Request) -> str:
    security_cfg: SecurityConfig | None = getattr(request.app.state, "security_config", None)
    if security_cfg is not None and security_cfg.trust_proxy_headers:
        forwarded_for = request.headers.get("X-Forwarded-For")
        if forwarded_for:
            leftmost = forwarded_for.split(",", 1)[0].strip()
            if leftmost:
                return leftmost
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def _rate_limit_key(request: Request, user: AuthUser | None = None) -> str:
    if user is not None:
        return f"user:{user.id}"
    return f"ip:{_get_client_ip(request)}"


def _enforce_rate_limit(
    request: Request,
    *,
    bucket: str,
    key: str,
    limit: int,
    window_seconds: int,
    user_id: int | None = None,
    session_id: str | None = None,
) -> None:
    security_cfg: SecurityConfig | None = getattr(request.app.state, "security_config", None)
    limiter: SlidingWindowRateLimiter | DatabaseRateLimiter | None = getattr(
        request.app.state, "rate_limiter", None
    )
    if security_cfg is None or not security_cfg.rate_limit_enabled or limiter is None:
        return

    retry_after = limiter.check_and_record(
        bucket=bucket,
        key=key,
        limit=limit,
        window_seconds=window_seconds,
    )
    if retry_after is not None:
        _log_audit(
            request,
            "rate_limit_exceeded",
            user_id=user_id,
            session_id=session_id,
            status_label="denied",
            detail=f"Rate limit exceeded on bucket '{bucket}' (retry after {retry_after}s).",
        )
        raise RateLimitExceededError(
            f"Rate limit exceeded. Please retry after {retry_after} seconds.",
            retry_after_seconds=retry_after,
        )


def _extract_bearer_token(request: Request) -> str | None:
    auth_header = request.headers.get("Authorization")
    if auth_header:
        parts = auth_header.strip().split(" ", 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            token = parts[1].strip()
            if token:
                return token
    cookie_token = request.cookies.get(SESSION_COOKIE_NAME)
    if cookie_token:
        cleaned = cookie_token.strip()
        if cleaned:
            return cleaned
    return None


def _set_session_cookie(
    request: Request,
    response: Response,
    token: str,
    auth_service: AuthService,
) -> None:
    security_cfg: SecurityConfig | None = getattr(request.app.state, "security_config", None)
    cookie_secure = bool(security_cfg.cookie_secure) if security_cfg is not None else False
    token_ttl_seconds = max(1, int(getattr(auth_service, "_token_ttl_hours", 24)) * 3600)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=cookie_secure,
        max_age=token_ttl_seconds,
        path="/",
    )


def _clear_session_cookie(request: Request, response: Response) -> None:
    security_cfg: SecurityConfig | None = getattr(request.app.state, "security_config", None)
    cookie_secure = bool(security_cfg.cookie_secure) if security_cfg is not None else False
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        samesite="lax",
        secure=cookie_secure,
    )


def _require_auth_user(request: Request, *, always_require: bool = False) -> AuthUser | None:
    """Authenticate Bearer token. Returns AuthUser when required, or None when auth is disabled."""
    require_auth: bool = getattr(request.app.state, "require_auth", True)
    auth_service = _get_auth_service(request)

    if not require_auth and not always_require:
        return None

    if auth_service is None:
        raise AuthenticationRequiredError("Authentication service is not configured.")

    raw_token = _extract_bearer_token(request)
    if not raw_token:
        raise AuthenticationRequiredError()

    user = auth_service.authenticate_token(raw_token)
    if user is None:
        raise AuthenticationRequiredError("Invalid, expired, or revoked Bearer token.")
    return user


def _require_admin_user(request: Request, *, endpoint: str) -> AuthUser:
    """Require an authenticated admin user; log admin_access_denied and raise 403 otherwise."""
    user = _require_auth_user(request, always_require=True)
    assert user is not None
    if user.role != "admin":
        _log_audit(
            request,
            "admin_access_denied",
            user_id=user.id,
            session_id=None,
            status_label="denied",
            detail=f"Non-admin user '{user.username}' attempted to access {endpoint}.",
        )
        raise AdminForbiddenError()
    return user


def _log_audit(
    request: Request,
    action: str,
    *,
    user_id: int | None = None,
    session_id: str | None = None,
    status_label: str = "ok",
    detail: str | None = None,
) -> None:
    auth_service = _get_auth_service(request)
    if auth_service is not None:
        auth_service.log_audit(
            action,
            user_id=user_id,
            session_id=session_id,
            status=status_label,
            detail=detail,
        )


def _require_session(
    request: Request,
    session_id: str,
    user: AuthUser | None,
) -> DatasetSession:
    store = _get_store(request)
    owner_id = user.id if user is not None else None
    session = store.get_session(session_id, owner_id=owner_id)
    if session is None:
        if owner_id is not None and store.session_exists(session_id):
            _log_audit(
                request,
                "ownership_denied",
                user_id=owner_id,
                session_id=session_id,
                status_label="denied",
                detail="Attempted access to a dataset session owned by another user.",
            )
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "SESSION_NOT_FOUND",
                "message": "Dataset session not found or expired. Please upload a dataset.",
            },
        )
    return session


def _build_quality_response(session: DatasetSession) -> DataQualityResponse:
    diagnostics = diagnose_dataset(session.df)
    return DataQualityResponse(
        missing_values=diagnostics["missing_values"],
        duplicate_row_count=diagnostics["duplicate_row_count"],
        outliers=diagnostics["outliers"],
        inconsistent_types=diagnostics["inconsistent_types"],
        version_number=session.version_number,
        is_modified=session.is_modified,
        can_undo=session.can_undo,
        applied_steps=list(session.applied_steps),
    )


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------


@router.get("/", response_model=HealthResponse, tags=["health"])
async def health_check() -> HealthResponse:
    """Service health/status endpoint."""
    return HealthResponse(status="ok")


@router.get(
    "/health/ready",
    response_model=ReadinessResponse,
    tags=["health"],
    responses={503: {"model": ReadinessResponse, "description": "Service dependencies unavailable."}},
)
async def readiness_check(request: Request) -> JSONResponse:
    """Deep readiness probe checking DB connectivity, storage writability, and Gemini config."""
    checks: dict[str, object] = {}
    healthy = True

    db_engine = getattr(request.app.state, "db_engine", None)
    if db_engine is not None:
        try:
            with db_engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            checks["database"] = "ok"
        except Exception:
            checks["database"] = "error"
            healthy = False
    else:
        checks["database"] = "not_configured"

    store = getattr(request.app.state, "session_store", None)
    if isinstance(store, PersistentSessionStore):
        try:
            storage_dir = store._storage_dir
            storage_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=storage_dir, prefix=".ready_", delete=True) as probe:
                probe.write(b"ok")
                probe.flush()
            checks["storage"] = "ok"
        except Exception:
            checks["storage"] = "error"
            healthy = False
    else:
        checks["storage"] = "in_memory"

    try:
        get_gemini_config()
        checks["gemini_configured"] = True
    except ValueError:
        checks["gemini_configured"] = False

    payload = ReadinessResponse(
        status="ok" if healthy else "degraded",
        checks=checks,
    )
    return JSONResponse(
        status_code=status.HTTP_200_OK if healthy else status.HTTP_503_SERVICE_UNAVAILABLE,
        content=payload.model_dump(),
    )


# ---------------------------------------------------------------------------
# Authentication & Audit Logs (NFR-03, NFR-04, NFR-11)
# ---------------------------------------------------------------------------


@router.post(
    "/api/auth/register",
    response_model=AuthTokenResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["auth"],
)
async def register_user(
    payload: AuthCredentialsRequest,
    request: Request,
    response: Response,
) -> AuthTokenResponse:
    """Register a local user account, set HttpOnly session cookie, and return a Bearer token."""
    security_cfg: SecurityConfig | None = getattr(request.app.state, "security_config", None)
    if security_cfg is not None:
        _enforce_rate_limit(
            request,
            bucket="auth",
            key=f"ip:{_get_client_ip(request)}",
            limit=security_cfg.rate_limit_auth_per_min,
            window_seconds=60,
        )
    auth_service = _get_auth_service(request)
    if auth_service is None:
        raise AuthenticationRequiredError("Authentication service is not configured.")
    user, raw_token = auth_service.register(payload.username, payload.password)
    _set_session_cookie(request, response, raw_token, auth_service)
    return AuthTokenResponse(
        access_token=raw_token,
        token_type="bearer",
        user=AuthUserSchema(id=user.id, username=user.username, role=user.role),
    )


@router.post(
    "/api/auth/login",
    response_model=AuthTokenResponse,
    status_code=status.HTTP_200_OK,
    tags=["auth"],
)
async def login_user(
    payload: AuthCredentialsRequest,
    request: Request,
    response: Response,
) -> AuthTokenResponse:
    """Authenticate an existing user, set HttpOnly session cookie, and return a Bearer token."""
    security_cfg: SecurityConfig | None = getattr(request.app.state, "security_config", None)
    if security_cfg is not None:
        _enforce_rate_limit(
            request,
            bucket="auth",
            key=f"ip:{_get_client_ip(request)}",
            limit=security_cfg.rate_limit_auth_per_min,
            window_seconds=60,
        )
    auth_service = _get_auth_service(request)
    if auth_service is None:
        raise AuthenticationRequiredError("Authentication service is not configured.")
    user, raw_token = auth_service.login(payload.username, payload.password)
    _set_session_cookie(request, response, raw_token, auth_service)
    return AuthTokenResponse(
        access_token=raw_token,
        token_type="bearer",
        user=AuthUserSchema(id=user.id, username=user.username, role=user.role),
    )


@router.post(
    "/api/auth/logout",
    response_model=StatusResponse,
    status_code=status.HTTP_200_OK,
    tags=["auth"],
)
async def logout_user(request: Request, response: Response) -> StatusResponse:
    """Revoke the caller's active session token and clear the HttpOnly session cookie."""
    _require_auth_user(request, always_require=True)
    raw_token = _extract_bearer_token(request)
    auth_service = _get_auth_service(request)
    if auth_service is not None and raw_token:
        auth_service.logout(raw_token)
    _clear_session_cookie(request, response)
    return StatusResponse(status="ok")


@router.get(
    "/api/auth/me",
    response_model=AuthUserSchema,
    status_code=status.HTTP_200_OK,
    tags=["auth"],
)
async def get_current_user(request: Request) -> AuthUserSchema:
    """Return the authenticated user's profile."""
    user = _require_auth_user(request, always_require=True)
    assert user is not None
    return AuthUserSchema(id=user.id, username=user.username, role=user.role)


@router.get(
    "/api/sessions",
    response_model=SessionListResponse,
    status_code=status.HTTP_200_OK,
    tags=["datasets"],
)
async def list_user_sessions(request: Request) -> SessionListResponse:
    """List non-expired dataset sessions belonging to the authenticated user."""
    user = _require_auth_user(request)
    owner_id = user.id if user is not None else None
    items = _get_store(request).list_sessions(owner_id=owner_id)
    return SessionListResponse(sessions=[SessionSummaryItem(**item) for item in items])


@router.get(
    "/api/audit-logs",
    response_model=AuditLogListResponse,
    status_code=status.HTTP_200_OK,
    tags=["auth"],
)
async def list_user_audit_logs(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
) -> AuditLogListResponse:
    """Return recent security and lifecycle audit logs for the authenticated user."""
    user = _require_auth_user(request, always_require=True)
    assert user is not None
    auth_service = _get_auth_service(request)
    if auth_service is None:
        return AuditLogListResponse(logs=[])
    logs = auth_service.list_audit_logs(user_id=user.id, limit=limit)
    return AuditLogListResponse(logs=[AuditLogItem(**entry) for entry in logs])


# ---------------------------------------------------------------------------
# Admin Endpoints (SRS §2.3)
# ---------------------------------------------------------------------------


@router.get(
    "/api/admin/audit-logs",
    response_model=AuditLogListResponse,
    status_code=status.HTTP_200_OK,
    tags=["admin"],
)
async def list_admin_audit_logs(
    request: Request,
    limit: int = Query(default=100, ge=1, le=500),
) -> AuditLogListResponse:
    """Return system-wide audit logs across all users (admin-only)."""
    _require_admin_user(request, endpoint="GET /api/admin/audit-logs")
    auth_service = _get_auth_service(request)
    if auth_service is None:
        return AuditLogListResponse(logs=[])
    logs = auth_service.list_all_audit_logs(limit=limit)
    return AuditLogListResponse(logs=[AuditLogItem(**entry) for entry in logs])


@router.get(
    "/api/admin/users",
    response_model=AdminUserListResponse,
    status_code=status.HTTP_200_OK,
    tags=["admin"],
)
async def list_admin_users(request: Request) -> AdminUserListResponse:
    """Return registered users and their active session counts (admin-only)."""
    _require_admin_user(request, endpoint="GET /api/admin/users")
    auth_service = _get_auth_service(request)
    if auth_service is None:
        return AdminUserListResponse(users=[])
    users = auth_service.list_users_summary()
    return AdminUserListResponse(users=[AdminUserItem(**u) for u in users])


@router.post(
    "/api/admin/purge-expired",
    response_model=PurgeExpiredResponse,
    status_code=status.HTTP_200_OK,
    tags=["admin"],
)
async def admin_purge_expired_sessions(request: Request) -> PurgeExpiredResponse:
    """Purge all expired dataset sessions and their disk snapshots (admin-only)."""
    admin_user = _require_admin_user(request, endpoint="POST /api/admin/purge-expired")
    purged = _get_store(request).purge_expired_sessions()
    _log_audit(
        request,
        "admin_purge_expired",
        user_id=admin_user.id,
        session_id=None,
        status_label="ok",
        detail=f"Purged {purged} expired session(s).",
    )
    return PurgeExpiredResponse(purged_sessions=purged)


# ---------------------------------------------------------------------------
# Dataset Upload, Profiling, Deletion & Chat
# ---------------------------------------------------------------------------


@router.post(
    "/api/upload",
    response_model=UploadResponse,
    status_code=status.HTTP_200_OK,
    tags=["datasets"],
)
async def upload_dataset(
    request: Request,
    file: UploadFile = File(...),
) -> UploadResponse:
    """Validate and load a CSV or XLSX dataset, returning a session ID and overview."""
    user = _require_auth_user(request)
    security_cfg: SecurityConfig | None = getattr(request.app.state, "security_config", None)
    if security_cfg is not None:
        _enforce_rate_limit(
            request,
            bucket="upload",
            key=_rate_limit_key(request, user),
            limit=security_cfg.rate_limit_upload_per_hour,
            window_seconds=3600,
            user_id=user.id if user is not None else None,
        )
    limits = _get_limits(request)
    safe_filename = _sanitize_filename(file.filename)

    # Check extension early before buffering bytes, without trusting MIME type
    ext = PurePosixPath(safe_filename).suffix.lower() if safe_filename else ""
    if ext not in ALLOWED_EXTENSIONS:
        await file.close()
        raise UnsupportedFileError(
            f"Unsupported file format '{ext or 'none'}'. Only .csv and .xlsx files are supported."
        )

    content = await _read_bounded_upload(
        file,
        max_bytes=limits.max_upload_size_bytes,
        max_mb=limits.max_upload_size_mb,
    )

    df = load_dataset(content=content, filename=safe_filename, limits=limits)
    overview = build_dataset_overview(df)
    owner_id = user.id if user is not None else None
    session = _get_store(request).create_session(
        filename=safe_filename,
        df=df,
        overview=overview,
        owner_id=owner_id,
    )

    _log_audit(
        request,
        "dataset_upload",
        user_id=owner_id,
        session_id=session.session_id,
        status_label="ok",
        detail=f"Uploaded dataset '{session.filename}' ({overview['row_count']} rows, {overview['column_count']} cols).",
    )

    return UploadResponse(
        session_id=session.session_id,
        filename=session.filename,
        overview=DatasetOverviewSchema(**session.overview),
    )


@router.get(
    "/api/dataset/{session_id}",
    response_model=DatasetOverviewSchema,
    tags=["datasets"],
)
async def get_dataset_profile(
    session_id: str,
    request: Request,
) -> DatasetOverviewSchema:
    """Return the dataset overview for an active session, or HTTP 404 if unknown/expired/not owned."""
    user = _require_auth_user(request)
    session = _require_session(request, session_id, user)
    return DatasetOverviewSchema(**session.overview)


@router.delete(
    "/api/dataset/{session_id}",
    response_model=StatusResponse,
    status_code=status.HTTP_200_OK,
    tags=["datasets"],
)
async def delete_dataset_session(
    session_id: str,
    request: Request,
) -> StatusResponse:
    """Delete a dataset session and its persisted files if owned by the caller."""
    user = _require_auth_user(request)
    _require_session(request, session_id, user)
    owner_id = user.id if user is not None else None
    deleted = _get_store(request).delete_session(session_id, owner_id=owner_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "SESSION_NOT_FOUND",
                "message": "Dataset session not found or expired. Please upload a dataset.",
            },
        )
    _log_audit(
        request,
        "dataset_delete",
        user_id=owner_id,
        session_id=session_id,
        status_label="ok",
        detail="Deleted dataset session and persisted files.",
    )
    return StatusResponse(status="deleted")


@router.post(
    "/api/chat",
    response_model=ChatResponse,
    tags=["chat"],
)
async def chat_with_dataset(
    payload: ChatRequest,
    request: Request,
) -> ChatResponse:
    """Answer a natural-language question grounded in deterministic tools for the session."""
    user = _require_auth_user(request)
    security_cfg: SecurityConfig | None = getattr(request.app.state, "security_config", None)
    if security_cfg is not None:
        _enforce_rate_limit(
            request,
            bucket="chat",
            key=_rate_limit_key(request, user),
            limit=security_cfg.rate_limit_chat_per_min,
            window_seconds=60,
            user_id=user.id if user is not None else None,
            session_id=payload.session_id.strip() or None,
        )
    session_id = payload.session_id.strip()
    question = payload.question.strip()

    if not session_id:
        raise AgentInputError("A valid session_id is required.")
    if not question:
        raise AgentInputError("Question cannot be empty.")
    if len(question) > MAX_QUESTION_LENGTH:
        raise AgentInputError(
            f"Question exceeds the maximum allowed length of {MAX_QUESTION_LENGTH} characters."
        )

    session = _require_session(request, session_id, user)

    agent = request.app.state.agent_factory()
    agent_result = agent.analyze(
        df=session.df,
        question=question,
        overview=session.overview,
    )

    _log_audit(
        request,
        "dataset_chat",
        user_id=user.id if user is not None else None,
        session_id=session.session_id,
        status_label="ok",
        detail=f"Executed analysis chat ({len(agent_result.tool_summary)} tool call(s)).",
    )

    return ChatResponse(
        answer=agent_result.answer,
        tool_summary=[ToolSummaryItem(**item) for item in agent_result.tool_summary],
        charts=[ChartSpecSchema(**chart) for chart in agent_result.charts],
    )


# ---------------------------------------------------------------------------
# Data Cleaning & Versioning (FR-08)
# ---------------------------------------------------------------------------


@router.get(
    "/api/dataset/{session_id}/quality",
    response_model=DataQualityResponse,
    tags=["cleaning"],
)
async def get_dataset_quality(
    session_id: str,
    request: Request,
) -> DataQualityResponse:
    """Run deterministic data-quality diagnostics on the active dataset version (FR-08)."""
    user = _require_auth_user(request)
    session = _require_session(request, session_id, user)
    return _build_quality_response(session)


@router.post(
    "/api/dataset/{session_id}/cleaning/preview",
    response_model=CleaningPreviewResponse,
    tags=["cleaning"],
)
async def preview_dataset_cleaning(
    session_id: str,
    payload: CleaningRequest,
    request: Request,
) -> CleaningPreviewResponse:
    """Preview a cleaning operation on a copy without mutating the session dataset."""
    user = _require_auth_user(request)
    session = _require_session(request, session_id, user)
    summary = preview_cleaning(
        df=session.df,
        operation=payload.operation,
        column=payload.column,
        strategy=payload.strategy,
        fill_value=payload.fill_value,
    )
    return CleaningPreviewResponse(**summary)


@router.post(
    "/api/dataset/{session_id}/cleaning/apply",
    response_model=CleaningStateResponse,
    tags=["cleaning"],
)
async def apply_dataset_cleaning(
    session_id: str,
    payload: CleaningRequest,
    request: Request,
) -> CleaningStateResponse:
    """Apply an allowlisted cleaning operation, preserving the original dataset and undo stack."""
    user = _require_auth_user(request)
    session = _require_session(request, session_id, user)
    cleaned_df, summary = apply_cleaning(
        df=session.df,
        operation=payload.operation,
        column=payload.column,
        strategy=payload.strategy,
        fill_value=payload.fill_value,
    )
    new_overview = build_dataset_overview(cleaned_df)
    owner_id = user.id if user is not None else None
    updated_session = _get_store(request).apply_transformation(
        session_id=session.session_id,
        new_df=cleaned_df,
        new_overview=new_overview,
        description=summary["description"],
        owner_id=owner_id,
    )
    if updated_session is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "SESSION_NOT_FOUND",
                "message": "Dataset session not found or expired. Please upload a dataset.",
            },
        )
    _log_audit(
        request,
        "dataset_clean_apply",
        user_id=owner_id,
        session_id=session.session_id,
        status_label="ok",
        detail=f"Applied {payload.operation} (v{updated_session.version_number}).",
    )
    return CleaningStateResponse(
        overview=DatasetOverviewSchema(**updated_session.overview),
        quality=_build_quality_response(updated_session),
        message=f"Applied: {summary['description']} (v{updated_session.version_number}).",
    )


@router.post(
    "/api/dataset/{session_id}/cleaning/undo",
    response_model=CleaningStateResponse,
    tags=["cleaning"],
)
async def undo_dataset_cleaning(
    session_id: str,
    request: Request,
) -> CleaningStateResponse:
    """Revert the active dataset to the previous version in the undo stack."""
    user = _require_auth_user(request)
    _require_session(request, session_id, user)
    owner_id = user.id if user is not None else None
    reverted = _get_store(request).undo_transformation(session_id, owner_id=owner_id)
    if reverted is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "SESSION_NOT_FOUND",
                "message": "Dataset session not found or expired. Please upload a dataset.",
            },
        )
    _log_audit(
        request,
        "dataset_clean_undo",
        user_id=owner_id,
        session_id=session_id,
        status_label="ok",
        detail=f"Reverted dataset to v{reverted.version_number}.",
    )
    version_label = "Original" if reverted.version_number == 0 else f"v{reverted.version_number}"
    return CleaningStateResponse(
        overview=DatasetOverviewSchema(**reverted.overview),
        quality=_build_quality_response(reverted),
        message=f"Reverted dataset to {version_label}.",
    )


@router.post(
    "/api/dataset/{session_id}/cleaning/reset",
    response_model=CleaningStateResponse,
    tags=["cleaning"],
)
async def reset_dataset_cleaning(
    session_id: str,
    request: Request,
) -> CleaningStateResponse:
    """Restore the active dataset to the untouched original uploaded version."""
    user = _require_auth_user(request)
    current = _require_session(request, session_id, user)
    was_modified = current.is_modified
    owner_id = user.id if user is not None else None
    restored = _get_store(request).reset_to_original(session_id, owner_id=owner_id)
    if restored is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "SESSION_NOT_FOUND",
                "message": "Dataset session not found or expired. Please upload a dataset.",
            },
        )
    _log_audit(
        request,
        "dataset_clean_reset",
        user_id=owner_id,
        session_id=session_id,
        status_label="ok",
        detail="Reset dataset to original version.",
    )
    msg = (
        "Dataset reset to original version."
        if was_modified
        else "Dataset is already at the original version."
    )
    return CleaningStateResponse(
        overview=DatasetOverviewSchema(**restored.overview),
        quality=_build_quality_response(restored),
        message=msg,
    )


# ---------------------------------------------------------------------------
# PDF Report Export (FR-09)
# ---------------------------------------------------------------------------


@router.post(
    "/api/dataset/{session_id}/report/pdf",
    tags=["reports"],
    responses={
        200: {
            "content": {"application/pdf": {}},
            "description": "Downloadable PDF analysis report.",
        }
    },
)
async def export_dataset_pdf_report(
    session_id: str,
    request: Request,
    payload: ReportExportRequest = Body(default_factory=ReportExportRequest),
) -> Response:
    """Generate and return a downloadable PDF analysis report for the active session (FR-09)."""
    user = _require_auth_user(request)
    security_cfg: SecurityConfig | None = getattr(request.app.state, "security_config", None)
    if security_cfg is not None:
        _enforce_rate_limit(
            request,
            bucket="export",
            key=_rate_limit_key(request, user),
            limit=security_cfg.rate_limit_export_per_min,
            window_seconds=60,
            user_id=user.id if user is not None else None,
            session_id=session_id,
        )
    session = _require_session(request, session_id, user)
    if len(payload.messages) > MAX_CHAT_ENTRIES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "REPORT_TOO_MANY_MESSAGES",
                "message": f"At most {MAX_CHAT_ENTRIES} chat messages may be included in a PDF report.",
            },
        )

    pdf_bytes = generate_pdf_report(
        session,
        payload.messages,
        chart_images=payload.chart_images,
    )
    _log_audit(
        request,
        "dataset_report_pdf",
        user_id=user.id if user is not None else None,
        session_id=session.session_id,
        status_label="ok",
        detail=(
            f"Exported PDF report ({len(payload.messages)} chat entries, "
            f"{len(payload.chart_images)} chart image(s))."
        ),
    )
    safe_stem = _safe_report_stem(session.filename)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{safe_stem}_report.pdf"',
            "Cache-Control": "no-store",
        },
    )


# ---------------------------------------------------------------------------
# Cleaned Dataset Export (SRS §11)
# ---------------------------------------------------------------------------


_ALLOWED_EXPORT_FORMATS = frozenset({"csv", "xlsx"})


@router.get(
    "/api/dataset/{session_id}/export",
    tags=["datasets"],
    responses={
        200: {
            "description": "Downloadable CSV or XLSX file for the active dataset version.",
        }
    },
)
async def export_cleaned_dataset(
    session_id: str,
    request: Request,
    export_format: str = Query(default="csv", alias="format"),
) -> Response:
    """Export the active dataset version as a downloadable CSV or XLSX file (SRS §11)."""
    user = _require_auth_user(request)
    security_cfg: SecurityConfig | None = getattr(request.app.state, "security_config", None)
    if security_cfg is not None:
        _enforce_rate_limit(
            request,
            bucket="export",
            key=_rate_limit_key(request, user),
            limit=security_cfg.rate_limit_export_per_min,
            window_seconds=60,
            user_id=user.id if user is not None else None,
            session_id=session_id,
        )
    session = _require_session(request, session_id, user)

    fmt = (export_format or "").strip().lower()
    if fmt not in _ALLOWED_EXPORT_FORMATS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "INVALID_EXPORT_FORMAT",
                "message": f"Unsupported export format '{export_format}'. Allowed formats are 'csv' and 'xlsx'.",
            },
        )

    safe_stem = _safe_report_stem(session.filename)
    version = int(session.version_number)

    if fmt == "csv":
        content_bytes = session.df.to_csv(index=False).encode("utf-8-sig")
        media_type = "text/csv; charset=utf-8"
        download_filename = f"{safe_stem}_v{version}.csv"
    else:
        export_df = session.df
        tz_cols = [
            col
            for col in export_df.columns
            if isinstance(export_df[col].dtype, pd.DatetimeTZDtype)
        ]
        if tz_cols:
            export_df = export_df.copy()
            for col in tz_cols:
                export_df[col] = export_df[col].dt.tz_localize(None)
        buf = io.BytesIO()
        export_df.to_excel(buf, index=False, engine="openpyxl")
        content_bytes = buf.getvalue()
        media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        download_filename = f"{safe_stem}_v{version}.xlsx"

    _log_audit(
        request,
        "dataset_export",
        user_id=user.id if user is not None else None,
        session_id=session.session_id,
        status_label="ok",
        detail=f"Exported dataset v{version} as {fmt.upper()} ({len(session.df)} rows).",
    )
    return Response(
        content=content_bytes,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{download_filename}"',
            "Cache-Control": "no-store",
        },
    )
