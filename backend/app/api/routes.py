"""FastAPI endpoints implementing the DataInsight AI MVP API contract."""

from __future__ import annotations

from pathlib import PurePosixPath
import re

from fastapi import APIRouter, Body, File, HTTPException, Request, Response, UploadFile, status

from app.agents.data_agent import MAX_QUESTION_LENGTH, AgentInputError
from app.analytics.cleaning import apply_cleaning, diagnose_dataset, preview_cleaning
from app.analytics.exceptions import FileTooLargeError, UnsupportedFileError
from app.analytics.loader import ALLOWED_EXTENSIONS, load_dataset
from app.analytics.profiling import build_dataset_overview
from app.analytics.report import MAX_CHAT_ENTRIES, generate_pdf_report
from app.core.config import AnalyticsLimits
from app.schemas.api import (
    ChartSpecSchema,
    ChatRequest,
    ChatResponse,
    CleaningPreviewResponse,
    CleaningRequest,
    CleaningStateResponse,
    DataQualityResponse,
    DatasetOverviewSchema,
    HealthResponse,
    ReportExportRequest,
    ToolSummaryItem,
    UploadResponse,
)
from app.services.session_store import DatasetSession, InMemorySessionStore

router = APIRouter()

_READ_CHUNK_BYTES = 64 * 1024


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


def _get_store(request: Request) -> InMemorySessionStore:
    return request.app.state.session_store


def _get_limits(request: Request) -> AnalyticsLimits:
    return request.app.state.analytics_limits


def _require_session(request: Request, session_id: str) -> DatasetSession:
    session = _get_store(request).get_session(session_id)
    if session is None:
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
    session = _require_session(request, session_id)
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
    session = _require_session(request, session_id)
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
    session = _require_session(request, session_id)
    cleaned_df, summary = apply_cleaning(
        df=session.df,
        operation=payload.operation,
        column=payload.column,
        strategy=payload.strategy,
        fill_value=payload.fill_value,
    )
    new_overview = build_dataset_overview(cleaned_df)
    updated_session = _get_store(request).apply_transformation(
        session_id=session.session_id,
        new_df=cleaned_df,
        new_overview=new_overview,
        description=summary["description"],
    )
    if updated_session is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "SESSION_NOT_FOUND",
                "message": "Dataset session not found or expired. Please upload a dataset.",
            },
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
    _require_session(request, session_id)
    reverted = _get_store(request).undo_transformation(session_id)
    if reverted is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "SESSION_NOT_FOUND",
                "message": "Dataset session not found or expired. Please upload a dataset.",
            },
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
    current = _require_session(request, session_id)
    was_modified = current.is_modified
    restored = _get_store(request).reset_to_original(session_id)
    if restored is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "SESSION_NOT_FOUND",
                "message": "Dataset session not found or expired. Please upload a dataset.",
            },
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
    session = _require_session(request, session_id)
    if len(payload.messages) > MAX_CHAT_ENTRIES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "REPORT_TOO_MANY_MESSAGES",
                "message": f"At most {MAX_CHAT_ENTRIES} chat messages may be included in a PDF report.",
            },
        )

    pdf_bytes = generate_pdf_report(session, payload.messages)
    safe_stem = _safe_report_stem(session.filename)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{safe_stem}_report.pdf"',
            "Cache-Control": "no-store",
        },
    )
