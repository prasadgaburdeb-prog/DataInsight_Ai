"""Controlled Gemini tool-calling agent for grounded tabular data analysis (FR-04)."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

import pandas as pd
from google import genai
from google.genai import errors as genai_errors
from google.genai import types

from app.analytics.charts import (
    MAX_HIST_BINS,
    MIN_HIST_BINS,
    build_chart_spec,
)
from app.analytics.exceptions import AnalyticsError, ToolValidationError
from app.analytics.profiling import build_dataset_overview
from app.analytics.serialization import sanitize_for_json
from app.analytics.tools import (
    MAX_TOP_N,
    get_category_frequencies,
    get_dataset_overview,
    get_grouped_sum,
    get_numeric_summary,
)
from app.core.config import GeminiConfig, get_gemini_config
from app.core.prompts import SYSTEM_INSTRUCTION, build_user_prompt

logger = logging.getLogger(__name__)

MAX_QUESTION_LENGTH = 2000

ALLOWLISTED_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "get_dataset_overview",
        "get_numeric_summary",
        "get_category_frequencies",
        "get_grouped_sum",
        "generate_chart",
    }
)


class AgentError(Exception):
    """Base controlled error for Gemini agent operations."""

    error_code: str = "AGENT_ERROR"

    def __init__(self, message: str, *, error_code: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        if error_code is not None:
            self.error_code = error_code


class AgentInputError(AgentError):
    """Raised when the user's question is empty or exceeds length limits."""

    error_code = "INVALID_QUESTION"


class AgentConfigurationError(AgentError):
    """Raised when GEMINI_API_KEY or GEMINI_MODEL is missing or invalid."""

    error_code = "AGENT_NOT_CONFIGURED"


class AgentAuthError(AgentError):
    """Raised when the Gemini API rejects credentials."""

    error_code = "GEMINI_AUTH_ERROR"


class AgentRateLimitError(AgentError):
    """Raised when the Gemini API returns a quota or rate-limit failure."""

    error_code = "GEMINI_RATE_LIMIT"


class AgentTimeoutError(AgentError):
    """Raised when the Gemini API times out or cannot be reached."""

    error_code = "GEMINI_TIMEOUT"


class AgentExecutionError(AgentError):
    """Raised for other controlled Gemini API or runtime failures."""

    error_code = "GEMINI_EXECUTION_ERROR"


@dataclass(frozen=True)
class ToolCallRecord:
    """Sanitized metadata for an executed (or rejected) tool call."""

    tool: str
    args: dict[str, Any]
    status: str  # "ok" | "error"
    error_code: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "tool": self.tool,
            "args": sanitize_for_json(self.args),
            "status": self.status,
        }
        if self.error_code is not None:
            payload["error_code"] = self.error_code
        return payload


@dataclass(frozen=True)
class AgentResponse:
    """Structured result returned by DataAnalysisAgent.analyze."""

    answer: str
    tool_summary: list[dict[str, Any]] = field(default_factory=list)
    charts: list[dict[str, Any]] = field(default_factory=list)
    model: str = ""


def build_tool_declarations() -> list[types.FunctionDeclaration]:
    """Return explicit allowlisted Gemini FunctionDeclarations."""
    return [
        types.FunctionDeclaration(
            name="get_dataset_overview",
            description=(
                "Return the dataset overview: row count, column count, column names, "
                "inferred data types, missing-value counts per column, duplicate-row count, "
                "numeric/categorical column lists, and data quality warnings."
            ),
            parameters_json_schema={
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        ),
        types.FunctionDeclaration(
            name="get_numeric_summary",
            description=(
                "Compute deterministic summary statistics (count, mean, median, min, max, "
                "sample std, null_count, non_finite_count) for a single numeric column."
            ),
            parameters_json_schema={
                "type": "object",
                "properties": {
                    "column": {
                        "type": "string",
                        "description": "Exact name of the numeric column to summarize.",
                    }
                },
                "required": ["column"],
                "additionalProperties": False,
            },
        ),
        types.FunctionDeclaration(
            name="get_category_frequencies",
            description=(
                "Compute top category value counts and percentages for a column with "
                "deterministic tie-breaking."
            ),
            parameters_json_schema={
                "type": "object",
                "properties": {
                    "column": {
                        "type": "string",
                        "description": "Exact name of the column to count categories for.",
                    },
                    "top_n": {
                        "type": "integer",
                        "description": f"Maximum number of top categories to return (1-{MAX_TOP_N}).",
                        "minimum": 1,
                        "maximum": MAX_TOP_N,
                    },
                },
                "required": ["column"],
                "additionalProperties": False,
            },
        ),
        types.FunctionDeclaration(
            name="get_grouped_sum",
            description=(
                "Compute grouped sums of a numeric value column grouped by a categorical "
                "or grouping column, with deterministic tie-breaking and exclusion counts."
            ),
            parameters_json_schema={
                "type": "object",
                "properties": {
                    "group_by_column": {
                        "type": "string",
                        "description": "Exact name of the grouping column.",
                    },
                    "value_column": {
                        "type": "string",
                        "description": "Exact name of the numeric column to sum.",
                    },
                    "top_n": {
                        "type": "integer",
                        "description": f"Maximum number of top groups to return (1-{MAX_TOP_N}).",
                        "minimum": 1,
                        "maximum": MAX_TOP_N,
                    },
                },
                "required": ["group_by_column", "value_column"],
                "additionalProperties": False,
            },
        ),
        types.FunctionDeclaration(
            name="generate_chart",
            description=(
                "Generate an interactive Plotly chart specification from validated dataset values. "
                "Supported chart types: 'bar' (category counts if y_column omitted, or grouped sum if y_column provided), "
                "'histogram' (distribution of a numeric x_column), 'line' (numeric y_column over x_column), "
                "and 'scatter' (numeric y_column vs numeric x_column)."
            ),
            parameters_json_schema={
                "type": "object",
                "properties": {
                    "chart_type": {
                        "type": "string",
                        "enum": ["bar", "line", "scatter", "histogram"],
                        "description": "Approved chart type to generate.",
                    },
                    "x_column": {
                        "type": "string",
                        "description": "Exact name of the x-axis (or primary/grouping) column.",
                    },
                    "y_column": {
                        "type": "string",
                        "description": "Exact name of the numeric y-axis column (required for line/scatter; optional for bar).",
                    },
                    "top_n": {
                        "type": "integer",
                        "description": f"Maximum number of bars for bar charts (1-{MAX_TOP_N}).",
                        "minimum": 1,
                        "maximum": MAX_TOP_N,
                    },
                    "nbins": {
                        "type": "integer",
                        "description": f"Number of bins for histograms ({MIN_HIST_BINS}-{MAX_HIST_BINS}).",
                        "minimum": MIN_HIST_BINS,
                        "maximum": MAX_HIST_BINS,
                    },
                    "title": {
                        "type": "string",
                        "description": "Optional short plain-text chart title.",
                    },
                },
                "required": ["chart_type", "x_column"],
                "additionalProperties": False,
            },
        ),
    ]


def _coerce_strict_int(value: Any, param_name: str) -> int:
    """Accept Python int or exact whole float (from JSON); reject booleans or fractional values."""
    if isinstance(value, bool):
        raise ToolValidationError(f"Parameter '{param_name}' must be an integer, not boolean.")
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    raise ToolValidationError(f"Parameter '{param_name}' must be an integer.")


def _validate_allowed_keys(args: dict[str, Any], allowed: set[str], required: set[str]) -> None:
    unexpected = sorted(set(args.keys()) - allowed)
    if unexpected:
        raise ToolValidationError(
            f"Unexpected argument(s): {', '.join(unexpected)}."
        )
    missing = sorted(required - set(args.keys()))
    if missing:
        raise ToolValidationError(
            f"Missing required argument(s): {', '.join(missing)}."
        )


def execute_allowlisted_tool(
    df: pd.DataFrame,
    tool_name: str,
    raw_args: dict[str, Any] | None,
    *,
    charts_sink: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], ToolCallRecord]:
    """Validate and execute one allowlisted deterministic tool.

    Never executes arbitrary code or unallowlisted functions. Returns a
    JSON-serializable response payload for Gemini plus a sanitized audit record.
    """
    args = dict(raw_args) if isinstance(raw_args, dict) else {}

    if tool_name not in ALLOWLISTED_TOOL_NAMES:
        logger.warning("Blocked unallowlisted tool call: %s", tool_name)
        payload = {
            "ok": False,
            "error": f"Tool '{tool_name}' is not allowlisted and cannot be executed.",
            "error_code": "TOOL_NOT_ALLOWED",
        }
        record = ToolCallRecord(
            tool=str(tool_name),
            args=args,
            status="error",
            error_code="TOOL_NOT_ALLOWED",
        )
        return payload, record

    try:
        if tool_name == "get_dataset_overview":
            _validate_allowed_keys(args, allowed=set(), required=set())
            result = get_dataset_overview(df)
        elif tool_name == "get_numeric_summary":
            _validate_allowed_keys(args, allowed={"column"}, required={"column"})
            result = get_numeric_summary(df, column=args["column"])
        elif tool_name == "get_category_frequencies":
            _validate_allowed_keys(args, allowed={"column", "top_n"}, required={"column"})
            top_n = _coerce_strict_int(args["top_n"], "top_n") if "top_n" in args else 10
            result = get_category_frequencies(df, column=args["column"], top_n=top_n)
        elif tool_name == "get_grouped_sum":
            _validate_allowed_keys(
                args,
                allowed={"group_by_column", "value_column", "top_n"},
                required={"group_by_column", "value_column"},
            )
            top_n = _coerce_strict_int(args["top_n"], "top_n") if "top_n" in args else 20
            result = get_grouped_sum(
                df,
                group_by_column=args["group_by_column"],
                value_column=args["value_column"],
                top_n=top_n,
            )
        elif tool_name == "generate_chart":
            _validate_allowed_keys(
                args,
                allowed={"chart_type", "x_column", "y_column", "top_n", "nbins", "title"},
                required={"chart_type", "x_column"},
            )
            top_n = _coerce_strict_int(args["top_n"], "top_n") if "top_n" in args else 15
            nbins = _coerce_strict_int(args["nbins"], "nbins") if "nbins" in args else 20
            chart_spec, metadata = build_chart_spec(
                df,
                chart_type=args["chart_type"],
                x_column=args["x_column"],
                y_column=args.get("y_column"),
                top_n=top_n,
                nbins=nbins,
                title=args.get("title"),
            )
            if charts_sink is not None:
                charts_sink.append(chart_spec)
            result = metadata
        else:  # pragma: no cover - guarded by ALLOWLISTED_TOOL_NAMES
            raise ToolValidationError(f"Unknown tool '{tool_name}'.")

        logger.info("Executed allowlisted tool '%s' successfully.", tool_name)
        payload = sanitize_for_json({"ok": True, "result": result})
        record = ToolCallRecord(tool=tool_name, args=args, status="ok")
        return payload, record

    except AnalyticsError as exc:
        logger.info("Tool '%s' returned validation error (%s).", tool_name, exc.error_code)
        payload = sanitize_for_json(
            {
                "ok": False,
                "error": exc.message,
                "error_code": exc.error_code,
            }
        )
        record = ToolCallRecord(
            tool=tool_name,
            args=args,
            status="error",
            error_code=exc.error_code,
        )
        return payload, record


def _map_sdk_exception(exc: Exception) -> AgentError:
    """Convert Gemini SDK / network exceptions into controlled AgentError subclasses.

    Never echoes raw exception messages that might leak secrets or stack details.
    """
    if isinstance(exc, AgentError):
        return exc

    if isinstance(exc, genai_errors.APIError):
        code = getattr(exc, "code", None)
        logger.warning("Gemini APIError encountered (status_code=%s).", code)
        if code in (401, 403):
            return AgentAuthError(
                "Gemini API authentication failed. Please verify the server API key."
            )
        if code == 429:
            return AgentRateLimitError(
                "Gemini API rate limit or quota reached. Please wait and retry shortly."
            )
        if code in (408, 504):
            return AgentTimeoutError(
                "Gemini API request timed out. Please retry your question."
            )
        return AgentExecutionError(
            "The AI model service returned an error while processing your request."
        )

    exc_type_name = type(exc).__name__.lower()
    if isinstance(exc, (TimeoutError, ConnectionError)) or "timeout" in exc_type_name or "connect" in exc_type_name:
        logger.warning("Gemini network/timeout failure (%s).", type(exc).__name__)
        return AgentTimeoutError(
            "Unable to reach the Gemini API before timeout. Please retry shortly."
        )

    logger.error("Unexpected Gemini agent error (%s).", type(exc).__name__)
    return AgentExecutionError(
        "An unexpected error occurred while generating the analysis response."
    )


def _extract_function_calls(response: Any) -> list[Any]:
    """Extract function calls from a Gemini response object safely."""
    candidates = getattr(response, "candidates", None) or []
    if candidates:
        content = getattr(candidates[0], "content", None)
        parts = getattr(content, "parts", None) or []
        calls = [part.function_call for part in parts if getattr(part, "function_call", None) is not None]
        if calls:
            return calls

    direct_calls = getattr(response, "function_calls", None)
    if direct_calls:
        return list(direct_calls)
    return []


def _extract_text(response: Any) -> str:
    """Extract assistant text from a Gemini response safely (empty string if absent)."""
    try:
        text = getattr(response, "text", None)
        if isinstance(text, str) and text.strip():
            return text.strip()
    except Exception:
        pass

    candidates = getattr(response, "candidates", None) or []
    if candidates:
        content = getattr(candidates[0], "content", None)
        parts = getattr(content, "parts", None) or []
        chunks = [
            part.text.strip()
            for part in parts
            if isinstance(getattr(part, "text", None), str) and part.text.strip()
        ]
        if chunks:
            return "\n".join(chunks)

    return ""


def _fallback_answer_from_tool(
    tool_name: str | None,
    result: dict[str, Any] | None,
) -> str:
    """Build a deterministic grounded summary if the model returns empty text after a valid tool call."""
    if not tool_name or not isinstance(result, dict):
        return "I could not generate a grounded response for that request. Please rephrase your question."

    if tool_name == "get_category_frequencies":
        col = result.get("column", "column")
        freqs = result.get("frequencies", [])
        lines = [f"Category counts for '{col}' ({result.get('non_null_count', 0)} non-null rows, {result.get('null_count', 0)} missing):"]
        for item in freqs:
            lines.append(f"- {item['value']}: {item['count']} ({item['percentage']}%)")
        return "\n".join(lines)

    if tool_name == "get_grouped_sum":
        grp = result.get("group_by_column", "group")
        val = result.get("value_column", "value")
        groups = result.get("groups", [])
        lines = [f"Grouped sum of '{val}' by '{grp}' (grand total: {result.get('grand_total')}):"]
        for item in groups:
            lines.append(f"- {item['group']}: {item['sum']} ({item['row_count']} rows)")
        return "\n".join(lines)

    if tool_name == "get_numeric_summary":
        col = result.get("column", "column")
        return (
            f"Numeric summary for '{col}': count={result.get('count')}, "
            f"mean={result.get('mean')}, median={result.get('median')}, "
            f"min={result.get('min')}, max={result.get('max')}, std={result.get('std')} "
            f"(nulls={result.get('null_count')})."
        )

    if tool_name == "get_dataset_overview":
        return (
            f"Dataset overview: {result.get('row_count')} rows, {result.get('column_count')} columns, "
            f"{result.get('duplicate_row_count')} duplicate rows."
        )

    if tool_name == "generate_chart":
        return f"Generated {result.get('chart_type', 'chart')} chart: {result.get('title', '')}."

    return "I could not generate a grounded response for that request. Please rephrase your question."


class DataAnalysisAgent:
    """Orchestrates Gemini function calling over allowlisted Pandas analytics tools."""

    def __init__(
        self,
        config: GeminiConfig | None = None,
        client: Any | None = None,
    ) -> None:
        if config is None:
            try:
                config = get_gemini_config()
            except ValueError as exc:
                raise AgentConfigurationError(str(exc)) from exc

        self.config = config
        self._tool_declarations = build_tool_declarations()

        if client is not None:
            self._client = client
        else:
            self._client = genai.Client(
                api_key=self.config.api_key,
                http_options=types.HttpOptions(timeout=self.config.timeout_seconds * 1000),
            )

    def _build_generate_config(self, *, allow_tools: bool) -> types.GenerateContentConfig:
        kwargs: dict[str, Any] = {
            "system_instruction": SYSTEM_INSTRUCTION,
            "temperature": 0.0,
            "automatic_function_calling": types.AutomaticFunctionCallingConfig(disable=True),
            "tools": [types.Tool(function_declarations=self._tool_declarations)],
        }
        if not allow_tools:
            # Keep tools declared so prior function_call/function_response turns remain valid,
            # while explicitly forbidding any further tool calls via FunctionCallingMode.NONE.
            kwargs["tool_config"] = types.ToolConfig(
                function_calling_config=types.FunctionCallingConfig(
                    mode=types.FunctionCallingConfigMode.NONE
                )
            )
        return types.GenerateContentConfig(**kwargs)

    def _call_model(
        self,
        contents: list[types.Content],
        *,
        allow_tools: bool,
    ) -> Any:
        gen_config = self._build_generate_config(allow_tools=allow_tools)
        try:
            return self._client.models.generate_content(
                model=self.config.model,
                contents=contents,
                config=gen_config,
            )
        except Exception as exc:
            raise _map_sdk_exception(exc) from exc

    def analyze(
        self,
        df: pd.DataFrame,
        question: str,
        overview: dict[str, Any] | None = None,
    ) -> AgentResponse:
        """Answer a natural-language question about a DataFrame using allowlisted tools."""
        if not isinstance(question, str) or not question.strip():
            raise AgentInputError("Question cannot be empty.")
        if len(question.strip()) > MAX_QUESTION_LENGTH:
            raise AgentInputError(
                f"Question exceeds the maximum allowed length of {MAX_QUESTION_LENGTH} characters."
            )

        dataset_overview = overview if overview is not None else build_dataset_overview(df)
        user_prompt = build_user_prompt(question=question, overview=dataset_overview)

        contents: list[types.Content] = [
            types.Content(
                role="user",
                parts=[types.Part.from_text(text=user_prompt)],
            )
        ]

        tool_records: list[ToolCallRecord] = []
        collected_charts: list[dict[str, Any]] = []
        last_ok_tool: tuple[str | None, dict[str, Any] | None] = (None, None)
        tool_calls_used = 0
        max_tool_calls = self.config.max_tool_calls

        # Bounded tool-calling loop
        while True:
            response = self._call_model(contents, allow_tools=True)
            function_calls = _extract_function_calls(response)

            if not function_calls:
                text = _extract_text(response) or _fallback_answer_from_tool(*last_ok_tool)
                return AgentResponse(
                    answer=text,
                    tool_summary=[r.to_dict() for r in tool_records],
                    charts=collected_charts,
                    model=self.config.model,
                )

            # Preserve exact model turn (including function_call parts & SDK metadata)
            candidates = getattr(response, "candidates", None) or []
            if candidates and getattr(candidates[0], "content", None) is not None:
                contents.append(candidates[0].content)
            else:
                model_parts = [
                    types.Part.from_function_call(
                        name=fc.name,
                        args=dict(fc.args or {}),
                    )
                    for fc in function_calls
                ]
                contents.append(types.Content(role="model", parts=model_parts))

            response_parts: list[types.Part] = []
            for fc in function_calls:
                fc_name = getattr(fc, "name", "")
                fc_args = getattr(fc, "args", None)
                fc_id = getattr(fc, "id", None)

                if tool_calls_used >= max_tool_calls:
                    payload = {
                        "ok": False,
                        "error": (
                            f"Tool call limit ({max_tool_calls}) reached for this turn. "
                            "Summarize only the results already obtained."
                        ),
                        "error_code": "TOOL_LIMIT_REACHED",
                    }
                    tool_records.append(
                        ToolCallRecord(
                            tool=str(fc_name),
                            args=dict(fc_args) if isinstance(fc_args, dict) else {},
                            status="error",
                            error_code="TOOL_LIMIT_REACHED",
                        )
                    )
                else:
                    tool_calls_used += 1
                    payload, record = execute_allowlisted_tool(
                        df, fc_name, fc_args, charts_sink=collected_charts
                    )
                    tool_records.append(record)
                    if payload.get("ok") and isinstance(payload.get("result"), dict):
                        last_ok_tool = (str(fc_name), payload["result"])

                part_kwargs: dict[str, Any] = {
                    "name": str(fc_name),
                    "response": payload,
                }
                if fc_id is not None:
                    part_kwargs["id"] = fc_id
                response_parts.append(types.Part.from_function_response(**part_kwargs))

            contents.append(types.Content(role="user", parts=response_parts))

            if tool_calls_used >= max_tool_calls:
                # Final synthesis turn with FunctionCallingMode.NONE so prior tool turns remain valid
                final_response = self._call_model(contents, allow_tools=False)
                text = _extract_text(final_response) or _fallback_answer_from_tool(*last_ok_tool)
                return AgentResponse(
                    answer=text,
                    tool_summary=[r.to_dict() for r in tool_records],
                    charts=collected_charts,
                    model=self.config.model,
                )
