"""FastAPI application entry point with explicit CORS, auth, persistence, and controlled errors."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.agents.data_agent import (
    AgentAuthError,
    AgentConfigurationError,
    AgentError,
    AgentExecutionError,
    AgentInputError,
    AgentRateLimitError,
    AgentTimeoutError,
    DataAnalysisAgent,
)
from app.analytics.exceptions import (
    AnalyticsError,
    FileTooLargeError,
)
from app.api.routes import router
from app.core.config import (
    AnalyticsLimits,
    get_analytics_limits,
    get_cors_origins,
    get_persistence_config,
)
from app.services.auth import AuthError, AuthService
from app.services.database import init_db
from app.services.session_store import InMemorySessionStore, PersistentSessionStore

logger = logging.getLogger(__name__)


def _error_response(status_code: int, code: str, message: str) -> JSONResponse:
    """Return the stable JSON error shape without leaking internals or secrets."""
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message}},
    )


def create_app(
    *,
    session_store: InMemorySessionStore | PersistentSessionStore | None = None,
    analytics_limits: AnalyticsLimits | None = None,
    agent_factory: Callable[[], DataAnalysisAgent] | None = None,
    cors_origins: list[str] | None = None,
    require_auth: bool = True,
    database_url: str | None = None,
    storage_dir: str | Path | None = None,
    admin_usernames: frozenset[str] | set[str] | list[str] | tuple[str, ...] | None = None,
) -> FastAPI:
    """Build and configure the DataInsight AI FastAPI application."""
    application = FastAPI(
        title="DataInsight AI API",
        version="1.0.0",
        description="LLM-powered Data Analyst Agent backed by deterministic Pandas tools.",
    )

    db_engine = None
    auth_service: AuthService | None = None

    if session_store is None or require_auth or database_url is not None:
        persistence_cfg = get_persistence_config(
            database_url=database_url,
            storage_dir=storage_dir,
            admin_usernames=admin_usernames,
        )
        db_engine, db_session_factory = init_db(persistence_cfg.database_url)
        auth_service = AuthService(
            session_factory=db_session_factory,
            token_ttl_hours=persistence_cfg.auth_token_ttl_hours,
            admin_usernames=persistence_cfg.admin_usernames,
        )
        if session_store is None:
            persistent_store = PersistentSessionStore(
                session_factory=db_session_factory,
                storage_dir=persistence_cfg.storage_dir,
                retention_hours=persistence_cfg.session_retention_hours,
            )
            persistent_store.purge_expired_sessions()
            session_store = persistent_store

    application.state.session_store = session_store
    application.state.auth_service = auth_service
    application.state.db_engine = db_engine
    application.state.require_auth = require_auth
    application.state.analytics_limits = analytics_limits or get_analytics_limits()
    application.state.agent_factory = agent_factory or DataAnalysisAgent

    origins = cors_origins if cors_origins is not None else get_cors_origins()
    if "*" in origins:
        raise ValueError("Wildcard '*' CORS origin is not allowed.")

    application.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Accept", "Authorization"],
        expose_headers=["Content-Disposition"],
    )

    @application.exception_handler(AuthError)
    async def handle_auth_error(_request: Request, exc: AuthError) -> JSONResponse:
        return _error_response(exc.status_code, exc.error_code, exc.message)

    @application.exception_handler(FileTooLargeError)
    async def handle_file_too_large(_request: Request, exc: FileTooLargeError) -> JSONResponse:
        return _error_response(status.HTTP_413_CONTENT_TOO_LARGE, exc.error_code, exc.message)

    @application.exception_handler(AnalyticsError)
    async def handle_analytics_error(_request: Request, exc: AnalyticsError) -> JSONResponse:
        return _error_response(status.HTTP_400_BAD_REQUEST, exc.error_code, exc.message)

    @application.exception_handler(AgentInputError)
    async def handle_agent_input_error(_request: Request, exc: AgentInputError) -> JSONResponse:
        return _error_response(status.HTTP_400_BAD_REQUEST, exc.error_code, exc.message)

    @application.exception_handler(AgentRateLimitError)
    async def handle_agent_rate_limit(_request: Request, exc: AgentRateLimitError) -> JSONResponse:
        return _error_response(status.HTTP_429_TOO_MANY_REQUESTS, exc.error_code, exc.message)

    @application.exception_handler(AgentTimeoutError)
    async def handle_agent_timeout(_request: Request, exc: AgentTimeoutError) -> JSONResponse:
        return _error_response(status.HTTP_504_GATEWAY_TIMEOUT, exc.error_code, exc.message)

    @application.exception_handler(AgentConfigurationError)
    @application.exception_handler(AgentAuthError)
    @application.exception_handler(AgentExecutionError)
    @application.exception_handler(AgentError)
    async def handle_agent_service_error(_request: Request, exc: AgentError) -> JSONResponse:
        return _error_response(status.HTTP_503_SERVICE_UNAVAILABLE, exc.error_code, exc.message)

    @application.exception_handler(RequestValidationError)
    async def handle_validation_error(_request: Request, _exc: RequestValidationError) -> JSONResponse:
        return _error_response(
            status.HTTP_400_BAD_REQUEST,
            "VALIDATION_ERROR",
            "Invalid request payload or missing required field.",
        )

    @application.exception_handler(HTTPException)
    async def handle_http_exception(_request: Request, exc: HTTPException) -> JSONResponse:
        if isinstance(exc.detail, dict) and "code" in exc.detail and "message" in exc.detail:
            return _error_response(
                exc.status_code,
                str(exc.detail["code"]),
                str(exc.detail["message"]),
            )
        return _error_response(
            exc.status_code,
            f"HTTP_{exc.status_code}",
            str(exc.detail) if exc.detail else "Request failed.",
        )

    @application.exception_handler(Exception)
    async def handle_unexpected_error(_request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled backend exception (%s).", type(exc).__name__)
        return _error_response(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "INTERNAL_SERVER_ERROR",
            "An unexpected server error occurred.",
        )

    application.include_router(router)
    return application


app = create_app()
