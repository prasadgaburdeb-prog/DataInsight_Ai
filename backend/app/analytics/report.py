"""Deterministic report context builder and PDF report renderer (SRS FR-09).

Generates structured, auditable PDF analysis reports that strictly separate:
- Section 1: Computed Findings (deterministic Pandas metrics)
- Section 2: Model-Generated Explanations (Gemini AI Q&A)

All functions are strictly read-only with respect to ``session.df`` and
normalize Unicode text safely so ``fpdf2`` never raises ``UnicodeEncodeError``.
"""

from __future__ import annotations

import base64
import binascii
from datetime import datetime, timezone
import io
import re
import struct
from typing import Any, Sequence
import unicodedata

from fpdf import FPDF
from fpdf.enums import XPos, YPos

from app.analytics.cleaning import diagnose_dataset
from app.analytics.exceptions import ToolValidationError
from app.analytics.profiling import build_dataset_overview
from app.analytics.serialization import sanitize_for_json
from app.analytics.tools import get_category_frequencies, get_numeric_summary
from app.services.session_store import DatasetSession

MAX_NUMERIC_COLUMNS = 15
MAX_CATEGORICAL_COLUMNS = 5
MAX_CATEGORY_TOP_N = 5
MAX_CHAT_ENTRIES = 50
MAX_REPORT_CHARTS = 5
MAX_CHART_PNG_BYTES = 1_500_000
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_DATA_URL_PREFIX = "data:image/png;base64,"

_UNICODE_REPLACEMENTS: dict[str, str] = {
    "\u2018": "'",   # left single quote
    "\u2019": "'",   # right single quote
    "\u201a": "'",   # single low-9 quote
    "\u201b": "'",   # single high-reversed-9 quote
    "\u201c": '"',   # left double quote
    "\u201d": '"',   # right double quote
    "\u201e": '"',   # double low-9 quote
    "\u2013": "-",   # en dash
    "\u2014": "--",  # em dash
    "\u2015": "--",  # horizontal bar
    "\u2212": "-",   # minus sign
    "\u2026": "...", # horizontal ellipsis
    "\u2022": "*",   # bullet
    "\u2023": ">",   # triangular bullet
    "\u25aa": "*",   # small black square
    "\u25cf": "*",   # black circle
    "\u00a0": " ",   # non-breaking space
    "\u200b": "",    # zero-width space
    "\u200c": "",    # zero-width non-joiner
    "\u200d": "",    # zero-width joiner
    "\ufeff": "",    # BOM
    "\u2192": "->",  # rightwards arrow
    "\u2190": "<-",  # leftwards arrow
    "\u2194": "<->", # left right arrow
    "\u2264": "<=",  # less-than or equal to
    "\u2265": ">=",  # greater-than or equal to
    "\u2260": "!=",  # not equal to
    "\u00d7": "x",   # multiplication sign
    "\u00f7": "/",   # division sign
    "\u20ac": "EUR", # euro sign
    "\u00a3": "GBP", # pound sign
    "\u00a5": "JPY", # yen sign
    "\u20b9": "INR", # rupee sign
}

_REPLACEMENT_PATTERN = re.compile(
    "|".join(re.escape(k) for k in _UNICODE_REPLACEMENTS)
)


def sanitize_pdf_text(value: Any, *, max_length: int | None = None) -> str:
    """Normalize arbitrary text into Latin-1-safe text for core PDF fonts.

    Guarantees ``text.encode("latin-1")`` will never fail and removes control
    characters other than newlines and tabs.
    """
    if value is None:
        return ""
    text = str(value)
    # Normalize line endings
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", "    ")
    # Replace common typographic / math / currency characters with ASCII equivalents
    text = _REPLACEMENT_PATTERN.sub(lambda m: _UNICODE_REPLACEMENTS[m.group(0)], text)
    # Decompose compatibility characters (e.g., full-width forms, superscripts)
    text = unicodedata.normalize("NFKC", text)
    # Strip control characters except newline
    text = "".join(ch for ch in text if ch == "\n" or ord(ch) >= 32)
    # Encode to latin-1 replacing any remaining unsupported glyphs (e.g. emoji, CJK)
    text = text.encode("latin-1", errors="replace").decode("latin-1")
    if max_length is not None and len(text) > max_length:
        text = text[: max_length - 3].rstrip() + "..."
    return text


def _extract_attr_or_key(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _decode_and_validate_png(raw_b64: str) -> bytes:
    """Strictly validate base64 encoding, PNG magic bytes, and size cap."""
    if not isinstance(raw_b64, str):
        raise ToolValidationError(
            "Chart image payload must be a base64-encoded PNG string.",
            error_code="INVALID_CHART_IMAGE",
        )
    payload = raw_b64.strip()
    if payload.lower().startswith(_PNG_DATA_URL_PREFIX):
        payload = payload[len(_PNG_DATA_URL_PREFIX) :].strip()
    if not payload:
        raise ToolValidationError(
            "Chart image payload cannot be empty.",
            error_code="INVALID_CHART_IMAGE",
        )
    # Reject obviously oversized base64 strings before decoding
    max_b64_len = (MAX_CHART_PNG_BYTES * 4) // 3 + 16
    if len(payload) > max_b64_len:
        raise ToolValidationError(
            f"Chart image exceeds the maximum allowed size of {MAX_CHART_PNG_BYTES} bytes.",
            error_code="INVALID_CHART_IMAGE",
        )
    try:
        png_bytes = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ToolValidationError(
            "Chart image is not valid base64 data.",
            error_code="INVALID_CHART_IMAGE",
        ) from exc

    if len(png_bytes) > MAX_CHART_PNG_BYTES:
        raise ToolValidationError(
            f"Chart image exceeds the maximum allowed size of {MAX_CHART_PNG_BYTES} bytes.",
            error_code="INVALID_CHART_IMAGE",
        )
    if not png_bytes.startswith(_PNG_SIGNATURE):
        raise ToolValidationError(
            "Chart image must be a valid PNG file.",
            error_code="INVALID_CHART_IMAGE",
        )
    return png_bytes


def _normalize_chart_images(chart_images: Sequence[Any] | None) -> list[dict[str, Any]]:
    if not chart_images:
        return []
    items = list(chart_images)
    if len(items) > MAX_REPORT_CHARTS:
        raise ToolValidationError(
            f"At most {MAX_REPORT_CHARTS} chart images may be embedded in a PDF report.",
            error_code="INVALID_CHART_IMAGE",
        )
    normalized: list[dict[str, Any]] = []
    for idx, item in enumerate(items, start=1):
        raw_title = str(_extract_attr_or_key(item, "title", "") or "").strip()
        title = raw_title or f"Computed Visualization {idx}"
        raw_b64 = _extract_attr_or_key(item, "png_base64", "")
        png_bytes = _decode_and_validate_png(raw_b64)
        normalized.append({"title": title, "png_bytes": png_bytes})
    return normalized


def _parse_png_dimensions(png_bytes: bytes) -> tuple[int, int] | None:
    """Read width and height from a PNG IHDR chunk if present."""
    if len(png_bytes) >= 24 and png_bytes[12:16] == b"IHDR":
        width, height = struct.unpack(">II", png_bytes[16:24])
        if width > 0 and height > 0:
            return int(width), int(height)
    return None


def _normalize_chat_entries(chat_entries: Sequence[Any] | None) -> list[dict[str, Any]]:
    if not chat_entries:
        return []

    normalized: list[dict[str, Any]] = []
    for entry in list(chat_entries)[:MAX_CHAT_ENTRIES]:
        question = str(_extract_attr_or_key(entry, "question", "") or "").strip()
        answer = str(_extract_attr_or_key(entry, "answer", "") or "").strip()

        raw_tools = _extract_attr_or_key(entry, "tool_summary", []) or []
        tool_summary: list[dict[str, Any]] = []
        for item in raw_tools:
            tool_name = str(_extract_attr_or_key(item, "tool", "") or "").strip()
            tool_args = _extract_attr_or_key(item, "args", {}) or {}
            tool_status = str(_extract_attr_or_key(item, "status", "ok") or "ok").strip()
            error_code = _extract_attr_or_key(item, "error_code", None)
            tool_summary.append(
                {
                    "tool": tool_name,
                    "args": dict(tool_args) if isinstance(tool_args, dict) else {},
                    "status": tool_status,
                    "error_code": str(error_code) if error_code is not None else None,
                }
            )

        raw_charts = _extract_attr_or_key(entry, "chart_titles", []) or []
        chart_titles = [str(title).strip() for title in raw_charts if str(title).strip()]

        normalized.append(
            {
                "question": question,
                "answer": answer,
                "tool_summary": tool_summary,
                "chart_titles": chart_titles,
            }
        )

    return normalized


def build_report_context(
    session: DatasetSession,
    chat_entries: Sequence[Any] | None = None,
) -> dict[str, Any]:
    """Build a read-only, JSON-safe report context from a ``DatasetSession``.

    Never mutates ``session.df`` or ``session.overview``.
    """
    df = session.df
    overview_full = build_dataset_overview(df)
    quality = diagnose_dataset(df)

    numeric_cols = list(overview_full.get("numeric_columns", []))[:MAX_NUMERIC_COLUMNS]
    numeric_summaries = [get_numeric_summary(df, col) for col in numeric_cols]

    categorical_cols = list(overview_full.get("categorical_columns", []))[:MAX_CATEGORICAL_COLUMNS]
    categorical_frequencies = [
        get_category_frequencies(df, col, top_n=MAX_CATEGORY_TOP_N)
        for col in categorical_cols
    ]

    # Build limitations & caveats
    limitations: list[str] = [
        (
            "Deterministic Computation Guarantee: All metrics in Section 1 (Computed Findings) "
            "are computed directly from the active dataset version using deterministic Pandas "
            "operations. Section 2 (Model-Generated Explanations) contains AI-generated text "
            "from Gemini and is separated from computed findings."
        ),
    ]

    for warning in overview_full.get("warnings", []):
        limitations.append(f"Dataset warning: {warning}")

    missing_issues = quality.get("missing_values", [])
    if missing_issues:
        total_missing_cells = sum(int(item["null_count"]) for item in missing_issues)
        limitations.append(
            f"Missing values detected: {total_missing_cells} missing cell(s) across "
            f"{len(missing_issues)} column(s). Summary statistics exclude null values."
        )

    dup_count = int(quality.get("duplicate_row_count", 0))
    if dup_count > 0:
        limitations.append(
            f"Duplicate rows detected: {dup_count} exact duplicate row(s) are present "
            "in the active dataset version."
        )

    outlier_issues = quality.get("outliers", [])
    if outlier_issues:
        total_outliers = sum(int(item["outlier_count"]) for item in outlier_issues)
        limitations.append(
            f"Statistical outliers detected: {total_outliers} IQR outlier value(s) across "
            f"{len(outlier_issues)} numeric column(s), which may skew mean values."
        )

    inconsistent_issues = quality.get("inconsistent_types", [])
    if inconsistent_issues:
        limitations.append(
            f"Inconsistent column types detected in {len(inconsistent_issues)} column(s); "
            "mixed values may affect grouping or numeric parsing."
        )

    total_numeric = len(overview_full.get("numeric_columns", []))
    if total_numeric > MAX_NUMERIC_COLUMNS:
        limitations.append(
            f"Numeric summaries are capped at the first {MAX_NUMERIC_COLUMNS} of "
            f"{total_numeric} numeric columns for report readability."
        )

    total_categorical = len(overview_full.get("categorical_columns", []))
    if total_categorical > MAX_CATEGORICAL_COLUMNS:
        limitations.append(
            f"Categorical frequency tables are capped at the first {MAX_CATEGORICAL_COLUMNS} of "
            f"{total_categorical} categorical columns (top {MAX_CATEGORY_TOP_N} values each)."
        )

    limitations.append(
        "MVP Local Session Note: Dataset sessions are stored temporarily in local backend "
        "memory and are cleared when the backend restarts. This report reflects the active "
        "dataset version at export time."
    )

    context: dict[str, Any] = {
        "dataset_identity": {
            "filename": session.filename,
            "version_number": int(session.version_number),
            "is_modified": bool(session.is_modified),
            "applied_steps": list(session.applied_steps),
            "analysis_date_utc": datetime.now(timezone.utc).isoformat(),
        },
        "computed_findings": {
            "overview": {
                "row_count": overview_full["row_count"],
                "column_count": overview_full["column_count"],
                "duplicate_row_count": overview_full["duplicate_row_count"],
                "null_counts": overview_full["null_counts"],
                "columns": overview_full["columns"],
                "dtypes": overview_full["dtypes"],
            },
            "numeric_summaries": numeric_summaries,
            "categorical_frequencies": categorical_frequencies,
            "data_quality": quality,
        },
        "limitations_and_caveats": limitations,
        "model_explanations": _normalize_chat_entries(chat_entries),
    }

    return sanitize_for_json(context)


def _fmt_number(value: Any, decimals: int = 2) -> str:
    if value is None:
        return "N/A"
    if isinstance(value, int) and not isinstance(value, bool):
        return f"{value:,}"
    try:
        num = float(value)
    except (TypeError, ValueError):
        return sanitize_pdf_text(value)
    if num.is_integer() and abs(num) < 1e12:
        return f"{int(num):,}"
    return f"{num:,.{decimals}f}"


class _DataInsightPDF(FPDF):
    """Custom FPDF subclass with clean header/footer styling."""

    def __init__(self, filename_label: str) -> None:
        super().__init__(orientation="P", unit="mm", format="A4")
        self._filename_label = sanitize_pdf_text(filename_label, max_length=60)
        self.set_auto_page_break(auto=True, margin=16)
        self.set_margins(left=14, top=14, right=14)
        self.alias_nb_pages()

    def header(self) -> None:
        if self.page_no() == 1:
            return
        self.set_font("Helvetica", "I", 8)
        self.set_text_color(100, 116, 139)
        self.cell(
            0,
            6,
            f"DataInsight AI Analysis Report  |  {self._filename_label}",
            align="L",
            new_x=XPos.LMARGIN,
            new_y=YPos.NEXT,
        )
        self.set_draw_color(226, 232, 240)
        self.line(self.l_margin, self.get_y(), self.w - self.r_margin, self.get_y())
        self.ln(3)

    def footer(self) -> None:
        self.set_y(-12)
        self.set_font("Helvetica", "I", 8)
        self.set_text_color(100, 116, 139)
        self.cell(
            0,
            8,
            f"Page {self.page_no()} of {{nb}}  |  Generated by DataInsight AI",
            align="C",
        )

    def section_heading(self, title: str, subtitle: str | None = None) -> None:
        if self.get_y() > self.h - 38:
            self.add_page()
        self.ln(3)
        self.set_x(self.l_margin)
        self.set_fill_color(241, 245, 249)
        self.set_draw_color(148, 163, 184)
        self.set_text_color(15, 23, 42)
        self.set_font("Helvetica", "B", 12)
        self.cell(
            self.epw,
            8.5,
            f"  {sanitize_pdf_text(title)}",
            border="L",
            fill=True,
            new_x=XPos.LMARGIN,
            new_y=YPos.NEXT,
        )
        if subtitle:
            self.set_x(self.l_margin)
            self.set_font("Helvetica", "I", 8.5)
            self.set_text_color(71, 85, 105)
            self.multi_cell(
                self.epw,
                5,
                sanitize_pdf_text(subtitle),
                new_x=XPos.LMARGIN,
                new_y=YPos.NEXT,
            )
        self.ln(2)

    def subheading(self, title: str) -> None:
        if self.get_y() > self.h - 28:
            self.add_page()
        self.ln(1.5)
        self.set_x(self.l_margin)
        self.set_font("Helvetica", "B", 10)
        self.set_text_color(30, 41, 59)
        self.cell(
            self.epw,
            6.5,
            sanitize_pdf_text(title),
            new_x=XPos.LMARGIN,
            new_y=YPos.NEXT,
        )

    def body_text(self, text: str, *, bold: bool = False, size: float = 9.0) -> None:
        self.set_x(self.l_margin)
        self.set_font("Helvetica", "B" if bold else "", size)
        self.set_text_color(30, 41, 59)
        self.multi_cell(
            self.epw,
            5.0,
            sanitize_pdf_text(text),
            new_x=XPos.LMARGIN,
            new_y=YPos.NEXT,
        )

    def render_table(
        self,
        headers: list[str],
        rows: list[list[str]],
        col_widths: list[float],
        alignments: list[str] | None = None,
    ) -> None:
        aligns = alignments or ["L"] * len(headers)
        row_height = 6.2

        def _draw_header() -> None:
            self.set_x(self.l_margin)
            self.set_fill_color(30, 41, 59)
            self.set_text_color(255, 255, 255)
            self.set_draw_color(203, 213, 225)
            self.set_font("Helvetica", "B", 8)
            for idx, header in enumerate(headers):
                self.cell(
                    col_widths[idx],
                    row_height,
                    sanitize_pdf_text(header, max_length=24),
                    border=1,
                    align=aligns[idx],
                    fill=True,
                )
            self.ln(row_height)

        if self.get_y() > self.h - 32:
            self.add_page()
        _draw_header()

        self.set_font("Helvetica", "", 8)
        self.set_draw_color(226, 232, 240)
        for row_idx, row in enumerate(rows):
            if self.get_y() > self.h - 20:
                self.add_page()
                _draw_header()
                self.set_font("Helvetica", "", 8)
                self.set_draw_color(226, 232, 240)

            self.set_x(self.l_margin)
            if row_idx % 2 == 1:
                self.set_fill_color(248, 250, 252)
                fill = True
            else:
                self.set_fill_color(255, 255, 255)
                fill = False
            self.set_text_color(30, 41, 59)
            for idx, cell_val in enumerate(row):
                max_chars = max(8, int(col_widths[idx] * 0.55))
                self.cell(
                    col_widths[idx],
                    row_height,
                    sanitize_pdf_text(cell_val, max_length=max_chars),
                    border=1,
                    align=aligns[idx],
                    fill=fill,
                )
            self.ln(row_height)
        self.ln(2)


def render_pdf_report(
    context: dict[str, Any],
    chart_images: Sequence[Any] | None = None,
) -> bytes:
    """Render a structured report context dictionary into PDF bytes using fpdf2."""
    validated_charts = _normalize_chart_images(chart_images)
    identity = context.get("dataset_identity", {})
    findings = context.get("computed_findings", {})
    overview = findings.get("overview", {})
    numeric_summaries = findings.get("numeric_summaries", [])
    categorical_frequencies = findings.get("categorical_frequencies", [])
    quality = findings.get("data_quality", {})
    limitations = context.get("limitations_and_caveats", [])
    explanations = context.get("model_explanations", [])

    filename = str(identity.get("filename", "dataset"))
    pdf = _DataInsightPDF(filename_label=filename)
    pdf.set_title(sanitize_pdf_text(f"DataInsight AI Report - {filename}"))
    pdf.set_author("DataInsight AI")
    pdf.add_page()

    # ------------------------------------------------------------------
    # Title Banner & Dataset Identity
    # ------------------------------------------------------------------
    pdf.set_fill_color(15, 23, 42)
    pdf.set_text_color(255, 255, 255)
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(
        pdf.epw,
        12,
        "  DataInsight AI - Dataset Analysis Report",
        fill=True,
        new_x=XPos.LMARGIN,
        new_y=YPos.NEXT,
    )
    pdf.ln(3)

    version_num = int(identity.get("version_number", 0))
    is_modified = bool(identity.get("is_modified", False))
    version_label = f"v{version_num} (Cleaned / Modified)" if is_modified else "v0 (Original Upload)"
    applied_steps = identity.get("applied_steps", []) or []
    analysis_date = str(identity.get("analysis_date_utc", ""))

    identity_rows = [
        ["Dataset Filename", sanitize_pdf_text(filename, max_length=90)],
        ["Dataset Version", version_label],
        ["Analysis Date (UTC)", sanitize_pdf_text(analysis_date, max_length=60)],
        [
            "Cleaning Steps Applied",
            f"{len(applied_steps)} step(s)" if applied_steps else "None (Original dataset)",
        ],
    ]
    pdf.render_table(
        headers=["Metadata Field", "Value"],
        rows=identity_rows,
        col_widths=[pdf.epw * 0.30, pdf.epw * 0.70],
        alignments=["L", "L"],
    )

    if applied_steps:
        pdf.set_x(pdf.l_margin)
        pdf.set_font("Helvetica", "B", 8.5)
        pdf.set_text_color(51, 65, 85)
        pdf.cell(
            pdf.epw,
            5.5,
            "Applied Cleaning History:",
            new_x=XPos.LMARGIN,
            new_y=YPos.NEXT,
        )
        for idx, step in enumerate(applied_steps, start=1):
            pdf.body_text(f"  {idx}. {step}", size=8.5)
        pdf.ln(1)

    # ------------------------------------------------------------------
    # Methodology & Limitations / Caveats
    # ------------------------------------------------------------------
    pdf.section_heading(
        "Methodology & Limitations / Caveats",
        "Scope, data-quality caveats, and separation of deterministic metrics from AI commentary.",
    )
    for note in limitations:
        pdf.body_text(f"* {note}", size=8.5)
    pdf.ln(2)

    # ------------------------------------------------------------------
    # Section 1: Computed Findings (Deterministic Pandas Metrics)
    # ------------------------------------------------------------------
    pdf.section_heading(
        "Section 1: Computed Findings (Deterministic Pandas Metrics)",
        "All values below were calculated deterministically from the active dataset without LLM estimation.",
    )

    # 1.1 Dataset Overview
    pdf.subheading("1.1 Dataset Overview")
    null_counts = overview.get("null_counts", {}) or {}
    total_nulls = sum(int(v) for v in null_counts.values())
    overview_rows = [
        ["Row Count", _fmt_number(overview.get("row_count", 0), decimals=0)],
        ["Column Count", _fmt_number(overview.get("column_count", 0), decimals=0)],
        ["Duplicate Rows", _fmt_number(overview.get("duplicate_row_count", 0), decimals=0)],
        ["Total Missing Cells", _fmt_number(total_nulls, decimals=0)],
    ]
    pdf.render_table(
        headers=["Metric", "Computed Value"],
        rows=overview_rows,
        col_widths=[pdf.epw * 0.50, pdf.epw * 0.50],
        alignments=["L", "R"],
    )

    columns = overview.get("columns", []) or []
    dtypes = overview.get("dtypes", {}) or {}
    if columns:
        schema_rows = [
            [
                str(col),
                str(dtypes.get(col, "unknown")),
                _fmt_number(null_counts.get(col, 0), decimals=0),
            ]
            for col in columns
        ]
        pdf.render_table(
            headers=["Column Name", "Data Type", "Null Count"],
            rows=schema_rows,
            col_widths=[pdf.epw * 0.50, pdf.epw * 0.30, pdf.epw * 0.20],
            alignments=["L", "L", "R"],
        )

    # 1.2 Numeric Column Summaries
    pdf.subheading("1.2 Numeric Column Summaries")
    if numeric_summaries:
        num_rows = [
            [
                str(item.get("column", "")),
                _fmt_number(item.get("count"), decimals=0),
                _fmt_number(item.get("null_count"), decimals=0),
                _fmt_number(item.get("mean")),
                _fmt_number(item.get("median")),
                _fmt_number(item.get("min")),
                _fmt_number(item.get("max")),
                _fmt_number(item.get("std")),
            ]
            for item in numeric_summaries
        ]
        w = pdf.epw
        pdf.render_table(
            headers=["Column", "Count", "Nulls", "Mean", "Median", "Min", "Max", "Std"],
            rows=num_rows,
            col_widths=[
                w * 0.22,
                w * 0.09,
                w * 0.08,
                w * 0.13,
                w * 0.12,
                w * 0.12,
                w * 0.12,
                w * 0.12,
            ],
            alignments=["L", "R", "R", "R", "R", "R", "R", "R"],
        )
    else:
        pdf.body_text("No numeric columns detected in the active dataset.", size=8.5)

    # 1.3 Top Categorical Frequencies
    pdf.subheading("1.3 Top Categorical Values")
    if categorical_frequencies:
        for cat in categorical_frequencies:
            col_name = str(cat.get("column", ""))
            unique_cnt = cat.get("unique_count", 0)
            null_cnt = cat.get("null_count", 0)
            pdf.body_text(
                f"Column '{col_name}' (Unique: {unique_cnt}, Nulls: {null_cnt}):",
                bold=True,
                size=8.5,
            )
            freqs = cat.get("frequencies", []) or []
            if freqs:
                freq_rows = [
                    [
                        str(f.get("value", "")),
                        _fmt_number(f.get("count", 0), decimals=0),
                        f"{_fmt_number(f.get('percentage', 0.0))}%",
                    ]
                    for f in freqs
                ]
                pdf.render_table(
                    headers=["Category Value", "Count", "Share (%)"],
                    rows=freq_rows,
                    col_widths=[pdf.epw * 0.60, pdf.epw * 0.20, pdf.epw * 0.20],
                    alignments=["L", "R", "R"],
                )
            else:
                pdf.body_text("  No non-null values found.", size=8.5)
    else:
        pdf.body_text("No categorical columns detected in the active dataset.", size=8.5)

    # 1.4 Data Quality Diagnostics
    pdf.subheading("1.4 Data Quality Diagnostics")
    missing_issues = quality.get("missing_values", []) or []
    outlier_issues = quality.get("outliers", []) or []
    inconsistent_issues = quality.get("inconsistent_types", []) or []
    dup_rows = int(quality.get("duplicate_row_count", 0))

    quality_summary_rows = [
        ["Columns with Missing Values", str(len(missing_issues))],
        ["Exact Duplicate Rows", _fmt_number(dup_rows, decimals=0)],
        ["Numeric Columns with IQR Outliers", str(len(outlier_issues))],
        ["Columns with Inconsistent Types", str(len(inconsistent_issues))],
    ]
    pdf.render_table(
        headers=["Quality Dimension", "Findings"],
        rows=quality_summary_rows,
        col_widths=[pdf.epw * 0.65, pdf.epw * 0.35],
        alignments=["L", "R"],
    )

    if missing_issues:
        pdf.render_table(
            headers=["Missing-Value Column", "Null Count", "Null %"],
            rows=[
                [
                    str(item["column"]),
                    _fmt_number(item["null_count"], decimals=0),
                    f"{_fmt_number(item['null_percentage'])}%",
                ]
                for item in missing_issues
            ],
            col_widths=[pdf.epw * 0.55, pdf.epw * 0.22, pdf.epw * 0.23],
            alignments=["L", "R", "R"],
        )

    if outlier_issues:
        pdf.render_table(
            headers=["Outlier Column", "Outlier Count", "Lower Bound", "Upper Bound"],
            rows=[
                [
                    str(item["column"]),
                    _fmt_number(item["outlier_count"], decimals=0),
                    _fmt_number(item["lower_bound"]),
                    _fmt_number(item["upper_bound"]),
                ]
                for item in outlier_issues
            ],
            col_widths=[pdf.epw * 0.40, pdf.epw * 0.20, pdf.epw * 0.20, pdf.epw * 0.20],
            alignments=["L", "R", "R", "R"],
        )

    if inconsistent_issues:
        for item in inconsistent_issues:
            pdf.body_text(
                f"* Inconsistent type in '{item['column']}': {item['details']}",
                size=8.5,
            )
        pdf.ln(1)

    # 1.5 Computed Visualizations (Embedded Chart PNGs)
    if validated_charts:
        pdf.subheading("1.5 Computed Visualizations")
        usable_width = pdf.epw
        max_img_height = 140.0
        for idx, chart in enumerate(validated_charts, start=1):
            png_bytes: bytes = chart["png_bytes"]
            dims = _parse_png_dimensions(png_bytes)
            if dims is not None:
                img_w, img_h = dims
                est_height = usable_width * (img_h / img_w)
                if est_height > max_img_height:
                    render_width = max_img_height * (img_w / img_h)
                    est_height = max_img_height
                else:
                    render_width = usable_width
            else:
                render_width = usable_width
                est_height = usable_width * 0.55

            if pdf.get_y() + est_height + 14 > pdf.h - pdf.b_margin:
                pdf.add_page()

            caption = sanitize_pdf_text(f"Figure {idx}: {chart['title']}", max_length=140)
            pdf.body_text(caption, bold=True, size=8.5)
            try:
                pdf.image(io.BytesIO(png_bytes), x=pdf.l_margin, w=render_width)
            except Exception as exc:
                raise ToolValidationError(
                    "Chart image could not be decoded as a valid PNG.",
                    error_code="INVALID_CHART_IMAGE",
                ) from exc
            pdf.ln(3)

    # ------------------------------------------------------------------
    # Section 2: Model-Generated Explanations (Gemini AI)
    # ------------------------------------------------------------------
    pdf.section_heading(
        "Section 2: Model-Generated Explanations (Gemini AI)",
        (
            "IMPORTANT: The entries below are AI-generated explanations produced by Gemini "
            "during interactive chat. They are explicitly separated from Section 1's "
            "deterministic Pandas findings."
        ),
    )

    if not explanations:
        pdf.body_text(
            "No model-generated Q&A explanations were included in this report export.",
            size=9.0,
        )
    else:
        for idx, entry in enumerate(explanations, start=1):
            if pdf.get_y() > pdf.h - 36:
                pdf.add_page()
            question = entry.get("question", "") or "(No question recorded)"
            answer = entry.get("answer", "") or "(No answer recorded)"
            tools = entry.get("tool_summary", []) or []
            charts = entry.get("chart_titles", []) or []

            pdf.set_x(pdf.l_margin)
            pdf.set_fill_color(248, 250, 252)
            pdf.set_draw_color(203, 213, 225)
            pdf.set_font("Helvetica", "B", 9.5)
            pdf.set_text_color(15, 23, 42)
            pdf.multi_cell(
                pdf.epw,
                5.8,
                sanitize_pdf_text(f"Q{idx}: {question}"),
                border="LTR",
                fill=True,
                new_x=XPos.LMARGIN,
                new_y=YPos.NEXT,
            )

            pdf.set_x(pdf.l_margin)
            pdf.set_font("Helvetica", "", 8.8)
            pdf.set_text_color(30, 41, 59)
            pdf.multi_cell(
                pdf.epw,
                5.0,
                sanitize_pdf_text(f"AI Explanation: {answer}"),
                border="LR",
                new_x=XPos.LMARGIN,
                new_y=YPos.NEXT,
            )

            meta_lines: list[str] = []
            if tools:
                tool_labels = [
                    f"{t.get('tool', 'unknown')} ({t.get('status', 'ok')})"
                    for t in tools
                ]
                meta_lines.append("Tools Used: " + ", ".join(tool_labels))
            if charts:
                meta_lines.append("Charts Referenced: " + ", ".join(str(c) for c in charts))

            footer_line = " | ".join(meta_lines) if meta_lines else "Tools Used: None recorded"
            pdf.set_x(pdf.l_margin)
            pdf.set_font("Helvetica", "I", 8)
            pdf.set_text_color(71, 85, 105)
            pdf.multi_cell(
                pdf.epw,
                5.0,
                sanitize_pdf_text(footer_line),
                border="LBR",
                new_x=XPos.LMARGIN,
                new_y=YPos.NEXT,
            )
            pdf.ln(2.5)

    return bytes(pdf.output())


def generate_pdf_report(
    session: DatasetSession,
    chat_entries: Sequence[Any] | None = None,
    chart_images: Sequence[Any] | None = None,
) -> bytes:
    """Build report context and render a PDF report for ``session``."""
    context = build_report_context(session, chat_entries)
    return render_pdf_report(context, chart_images=chart_images)
