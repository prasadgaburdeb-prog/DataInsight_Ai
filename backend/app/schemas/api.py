"""Pydantic schemas for the DataInsight AI MVP API contract."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class HealthResponse(BaseModel):
    status: str = "ok"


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
