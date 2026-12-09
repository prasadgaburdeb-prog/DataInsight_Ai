"""FastAPI endpoints implementing the DataInsight AI MVP API contract."""

from __future__ import annotations

from pathlib import PurePosixPath

from fastapi import APIRouter, File, HTTPException, Request, UploadFile, status

from app.agents.data_agent import MAX_QUESTION_LENGTH, AgentInputError
from app.analytics.exceptions import FileTooLargeError, UnsupportedFileError
from app.analytics.loader import ALLOWED_EXTENSIONS, load_dataset
from app.analytics.profiling import build_dataset_overview
from app.core.config import AnalyticsLimits
from app.schemas.api import (
    ChartSpecSchema,
    ChatRequest,
    ChatResponse,
    DatasetOverviewSchema,
    HealthResponse,
    ToolSummaryItem,
    UploadResponse,
)
from app.services.session_store import InMemorySessionStore

router = APIRouter()

_READ_CHUNK_BYTES = 64 * 1024


def _sanitize_filename(raw_filename: str | None) -> str:
    """Extract only the safe basename from a browser-supplied filename."""
    if not raw_filename:
        return ""
    normalized = raw_filename.replace("\\", "/").strip()
    return PurePosixPath(normalized).name.strip()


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


def _get_store(request: Request) -> InMemorySessionStore:
    return request.app.state.session_store


def _get_limits(request: Request) -> AnalyticsLimits:
    return request.app.state.analytics_limits


@router.get("/", response_model=HealthResponse, tags=["health"])
async def health_check() -> HealthResponse:
    """Service health/status endpoint."""
    return HealthResponse(status="ok")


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
    session = _get_store(request).create_session(
        filename=safe_filename,
        df=df,
        overview=overview,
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
    """Return the dataset overview for an active session, or HTTP 404 if unknown/expired."""
    session = _get_store(request).get_session(session_id)
    if session is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "SESSION_NOT_FOUND",
                "message": "Dataset session not found or expired. Please upload a dataset.",
            },
        )
    return DatasetOverviewSchema(**session.overview)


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

    session = _get_store(request).get_session(session_id)
    if session is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "SESSION_NOT_FOUND",
                "message": "Dataset session not found or expired. Please upload a dataset.",
            },
        )

    agent = request.app.state.agent_factory()
    agent_result = agent.analyze(
        df=session.df,
        question=question,
        overview=session.overview,
    )

    return ChatResponse(
        answer=agent_result.answer,
        tool_summary=[ToolSummaryItem(**item) for item in agent_result.tool_summary],
        charts=[ChartSpecSchema(**chart) for chart in agent_result.charts],
    )
