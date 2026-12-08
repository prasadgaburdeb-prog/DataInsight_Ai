"""Safe CSV and XLSX dataset loading with strict validation and limits."""

from __future__ import annotations

import csv
import io
import zipfile
from collections import Counter
from pathlib import Path
from typing import Iterable

import openpyxl
import pandas as pd

from app.analytics.exceptions import (
    DatasetLimitError,
    DuplicateHeaderError,
    FileTooLargeError,
    MalformedFileError,
    UnsupportedFileError,
)
from app.core.config import AnalyticsLimits, get_analytics_limits

ALLOWED_EXTENSIONS: frozenset[str] = frozenset({".csv", ".xlsx"})


def _validate_extension(filename: str) -> str:
    """Validate and return the normalized lowercase file extension."""
    if not filename or not filename.strip():
        raise UnsupportedFileError("Filename is required. Supported formats: .csv, .xlsx.")
    ext = Path(filename.strip()).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise UnsupportedFileError(
            f"Unsupported file format '{ext or 'none'}'. Only .csv and .xlsx files are supported."
        )
    return ext


def _validate_headers(raw_headers: Iterable[object], max_columns: int) -> list[str]:
    """Validate column count, non-empty headers, and absence of duplicate headers."""
    headers: list[str] = []
    for idx, cell in enumerate(raw_headers):
        name = "" if cell is None else str(cell).strip()
        if not name:
            raise MalformedFileError(
                f"Dataset contains an empty column header at column position {idx + 1}."
            )
        headers.append(name)

    if len(headers) == 0:
        raise MalformedFileError("Dataset has no header row or columns.")

    if len(headers) > max_columns:
        raise DatasetLimitError(
            f"Dataset has {len(headers)} columns, which exceeds the maximum limit of {max_columns}."
        )

    counts = Counter(headers)
    duplicates = sorted([col for col, count in counts.items() if count > 1])
    if duplicates:
        raise DuplicateHeaderError(
            f"Dataset contains duplicate column headers: {', '.join(duplicates)}."
        )

    return headers


def _decode_csv_bytes(content: bytes) -> str:
    """Decode CSV bytes safely while rejecting binary files."""
    if b"\x00" in content:
        raise MalformedFileError("CSV file appears to contain binary data and cannot be parsed.")
    for encoding in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise MalformedFileError("Unable to decode CSV file text.")


def _load_csv(content: bytes, limits: AnalyticsLimits) -> pd.DataFrame:
    """Validate and parse CSV content into a DataFrame."""
    text = _decode_csv_bytes(content)
    if not text.strip():
        raise MalformedFileError("CSV file is empty.")

    try:
        reader = csv.reader(io.StringIO(text))
        header_row = next(reader, None)
    except csv.Error as exc:
        raise MalformedFileError(f"Malformed CSV header: {exc}") from exc

    if header_row is None:
        raise MalformedFileError("CSV file is empty.")

    validated_headers = _validate_headers(header_row, limits.max_columns)

    try:
        df = pd.read_csv(
            io.StringIO(text),
            nrows=limits.max_rows + 1,
            keep_default_na=True,
        )
    except Exception as exc:
        raise MalformedFileError(f"Failed to parse CSV file: {exc}") from exc

    if len(df.columns) != len(validated_headers):
        raise MalformedFileError(
            "CSV column count does not match header row; file may be malformed."
        )

    # Normalize column names to match stripped validated headers
    df.columns = validated_headers

    if len(df) == 0:
        raise MalformedFileError("CSV file contains headers but no data rows.")

    if len(df) > limits.max_rows:
        raise DatasetLimitError(
            f"Dataset exceeds the maximum allowed limit of {limits.max_rows:,} rows."
        )

    return df


def _load_xlsx(content: bytes, limits: AnalyticsLimits) -> pd.DataFrame:
    """Validate and parse XLSX workbook content into a DataFrame."""
    bio = io.BytesIO(content)
    if not zipfile.is_zipfile(bio):
        raise MalformedFileError(
            "Uploaded .xlsx file is not a valid Excel workbook archive."
        )

    bio.seek(0)
    try:
        with zipfile.ZipFile(bio, "r") as zf:
            names = set(zf.namelist())
            if "xl/workbook.xml" not in names and "[Content_Types].xml" not in names:
                raise MalformedFileError(
                    "Uploaded .xlsx archive is missing required Excel workbook structure."
                )
    except zipfile.BadZipFile as exc:
        raise MalformedFileError("Uploaded .xlsx file is corrupted.") from exc

    bio.seek(0)
    wb = None
    try:
        wb = openpyxl.load_workbook(bio, read_only=True, data_only=True)
        if not wb.sheetnames:
            raise MalformedFileError("Excel workbook contains no worksheets.")
        ws = wb.active
        row_iter = ws.iter_rows(values_only=True)
        header_row = next(row_iter, None)
        if header_row is None:
            raise MalformedFileError("Excel worksheet is empty.")

        # Trim trailing empty cells in header row caused by Excel formatting
        header_list = list(header_row)
        while header_list and (header_list[-1] is None or str(header_list[-1]).strip() == ""):
            header_list.pop()

        validated_headers = _validate_headers(header_list, limits.max_columns)
        col_count = len(validated_headers)

        data_row_count = 0
        for row in row_iter:
            # Skip completely blank trailing rows
            row_slice = row[:col_count] if row else ()
            if all(cell is None or (isinstance(cell, str) and cell.strip() == "") for cell in row_slice):
                continue
            data_row_count += 1
            if data_row_count > limits.max_rows:
                raise DatasetLimitError(
                    f"Dataset exceeds the maximum allowed limit of {limits.max_rows:,} rows."
                )

        if data_row_count == 0:
            raise MalformedFileError("Excel worksheet contains headers but no data rows.")
    except (MalformedFileError, DatasetLimitError):
        raise
    except Exception as exc:
        raise MalformedFileError(f"Failed to inspect Excel workbook: {exc}") from exc
    finally:
        if wb is not None:
            wb.close()

    bio.seek(0)
    try:
        df = pd.read_excel(bio, engine="openpyxl")
    except Exception as exc:
        raise MalformedFileError(f"Failed to parse Excel workbook: {exc}") from exc

    # Drop completely empty rows/columns that Excel formatting can leave behind
    df = df.dropna(how="all").reset_index(drop=True)
    if len(df.columns) > col_count:
        df = df.iloc[:, :col_count]

    if len(df.columns) != col_count:
        raise MalformedFileError(
            "Excel column count does not match validated header row."
        )

    df.columns = validated_headers

    if len(df) == 0:
        raise MalformedFileError("Excel worksheet contains headers but no data rows.")

    if len(df) > limits.max_rows:
        raise DatasetLimitError(
            f"Dataset exceeds the maximum allowed limit of {limits.max_rows:,} rows."
        )

    return df


def load_dataset(
    content: bytes,
    filename: str,
    limits: AnalyticsLimits | None = None,
) -> pd.DataFrame:
    """Safely load a CSV or XLSX dataset from raw bytes with strict validation.

    Enforces extension allowlisting, byte-size limits, content validation,
    duplicate-header checks, and row/column limits.
    """
    active_limits = limits or get_analytics_limits()
    ext = _validate_extension(filename)

    if not isinstance(content, (bytes, bytearray)):
        raise MalformedFileError("File content must be raw bytes.")

    raw_bytes = bytes(content)
    if len(raw_bytes) == 0:
        raise MalformedFileError("Uploaded file is empty.")

    if len(raw_bytes) > active_limits.max_upload_size_bytes:
        raise FileTooLargeError(
            f"Uploaded file size ({len(raw_bytes):,} bytes) exceeds the maximum limit "
            f"of {active_limits.max_upload_size_mb} MB."
        )

    if ext == ".csv":
        return _load_csv(raw_bytes, active_limits)
    return _load_xlsx(raw_bytes, active_limits)


def load_dataset_from_path(
    file_path: str | Path,
    limits: AnalyticsLimits | None = None,
) -> pd.DataFrame:
    """Safely load a CSV or XLSX dataset from a local file path."""
    path = Path(file_path)
    if not path.is_file():
        raise MalformedFileError(f"File not found: {path.name}")
    active_limits = limits or get_analytics_limits()
    file_size = path.stat().st_size
    if file_size == 0:
        raise MalformedFileError("Uploaded file is empty.")
    if file_size > active_limits.max_upload_size_bytes:
        raise FileTooLargeError(
            f"File size ({file_size:,} bytes) exceeds the maximum limit "
            f"of {active_limits.max_upload_size_mb} MB."
        )
    return load_dataset(path.read_bytes(), path.name, limits=active_limits)
