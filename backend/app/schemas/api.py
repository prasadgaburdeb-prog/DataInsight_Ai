"""Pydantic schemas for the DataInsight AI MVP API contract."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class HealthResponse(BaseModel):
    status: str = "ok"


class ReadinessResponse(BaseModel):
    status: str
    checks: dict[str, Any] = Field(default_factory=dict)


class ColumnDetailSchema(BaseModel):
    name: str
    dtype: str
    role: str
    non_null_count: int
    null_count: int
    null_pct: float
    unique_count: int
    min: float | None = None
    max: float | None = None
    mean: float | None = None
    median: float | None = None
    top_value: Any = None
    top_count: int | None = None
    sample_values: list[Any] = Field(default_factory=list)


class DatasetOverviewSchema(BaseModel):
    row_count: int
    column_count: int
    columns: list[str]
    dtypes: dict[str, str]
    null_counts: dict[str, int]
    duplicate_row_count: int
    numeric_columns: list[str]
    categorical_columns: list[str]
    warnings: list[str] = Field(default_factory=list)
    completeness_pct: float = 100.0
    memory_usage_bytes: int = 0
    column_details: list[ColumnDetailSchema] = Field(default_factory=list)
    sample_rows: list[dict[str, Any]] = Field(default_factory=list)


class UploadResponse(BaseModel):
    session_id: str
    filename: str
    overview: DatasetOverviewSchema


class ChatRequest(BaseModel):
    session_id: str
    question: str


class ToolSummaryItem(BaseModel):
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)
    status: str
    error_code: str | None = None


class ChartSpecSchema(BaseModel):
    chart_type: str
    title: str
    data: list[dict[str, Any]]
    layout: dict[str, Any]
    notes: list[str] = Field(default_factory=list)


class ChatResponse(BaseModel):
    answer: str
    tool_summary: list[ToolSummaryItem] = Field(default_factory=list)
    charts: list[ChartSpecSchema] = Field(default_factory=list)


class ErrorDetail(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    error: ErrorDetail


class MissingValueIssueSchema(BaseModel):
    column: str
    null_count: int
    null_percentage: float


class OutlierIssueSchema(BaseModel):
    column: str
    outlier_count: int
    lower_bound: float
    upper_bound: float


class InconsistentTypeIssueSchema(BaseModel):
    column: str
    details: str


class DataQualityResponse(BaseModel):
    missing_values: list[MissingValueIssueSchema] = Field(default_factory=list)
    duplicate_row_count: int
    outliers: list[OutlierIssueSchema] = Field(default_factory=list)
    inconsistent_types: list[InconsistentTypeIssueSchema] = Field(default_factory=list)
    version_number: int = 0
    is_modified: bool = False
    can_undo: bool = False
    applied_steps: list[str] = Field(default_factory=list)


class CleaningRequest(BaseModel):
    operation: str
    column: str | None = None
    strategy: str | None = None
    fill_value: Any = None


class CleaningPreviewResponse(BaseModel):
    operation: str
    description: str
    before_row_count: int
    after_row_count: int
    rows_affected: int
    cells_affected: int
    before_null_total: int
    after_null_total: int
    before_duplicate_rows: int
    after_duplicate_rows: int
    warnings: list[str] = Field(default_factory=list)


class CleaningStateResponse(BaseModel):
    overview: DatasetOverviewSchema
    quality: DataQualityResponse
    message: str


class ReportChatEntry(BaseModel):
    question: str
    answer: str
    tool_summary: list[ToolSummaryItem] = Field(default_factory=list)
    chart_titles: list[str] = Field(default_factory=list)


class ReportChartImage(BaseModel):
    title: str
    png_base64: str


class ReportExportRequest(BaseModel):
    messages: list[ReportChatEntry] = Field(default_factory=list)
    chart_images: list[ReportChartImage] = Field(default_factory=list)


class AuthCredentialsRequest(BaseModel):
    username: str
    password: str


class AuthUserSchema(BaseModel):
    id: int
    username: str
    role: str = "user"


class AuthTokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: AuthUserSchema


class StatusResponse(BaseModel):
    status: str


class SessionSummaryItem(BaseModel):
    session_id: str
    filename: str
    version_number: int
    row_count: int
    column_count: int
    created_at: str
    expires_at: str | None = None


class SessionListResponse(BaseModel):
    sessions: list[SessionSummaryItem] = Field(default_factory=list)


class AuditLogItem(BaseModel):
    id: int
    action: str
    session_id: str | None = None
    status: str
    detail: str | None = None
    created_at: str
    username: str | None = None


class AuditLogListResponse(BaseModel):
    logs: list[AuditLogItem] = Field(default_factory=list)


class AdminUserItem(BaseModel):
    id: int
    username: str
    role: str = "user"
    session_count: int = 0
    created_at: str


class AdminUserListResponse(BaseModel):
    users: list[AdminUserItem] = Field(default_factory=list)


class PurgeExpiredResponse(BaseModel):
    purged_sessions: int
