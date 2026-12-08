"""Unit tests for safe CSV/XLSX loading and validation."""

from __future__ import annotations

import io
import zipfile

import openpyxl
import pytest

from app.analytics.exceptions import (
    DatasetLimitError,
    DuplicateHeaderError,
    FileTooLargeError,
    MalformedFileError,
    UnsupportedFileError,
)
from app.analytics.loader import load_dataset
from app.core.config import AnalyticsLimits


def _make_xlsx_bytes(rows: list[list[object]]) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def test_load_valid_csv_with_bom_and_missing_values() -> None:
    csv_text = "\ufeffregion,sales,units\nNorth,100.5,2\nSouth,,4\nEast,50.0,1\n"
    df = load_dataset(csv_text.encode("utf-8"), "sales.csv")

    assert list(df.columns) == ["region", "sales", "units"]
    assert len(df) == 3
    assert df["sales"].isna().sum() == 1
    assert df.loc[0, "region"] == "North"


def test_load_valid_xlsx() -> None:
    content = _make_xlsx_bytes(
        [
            ["region", "sales", "units"],
            ["North", 100.0, 2],
            ["South", None, 4],
            ["East", 50.0, 1],
        ]
    )
    df = load_dataset(content, "REPORT.XLSX")

    assert list(df.columns) == ["region", "sales", "units"]
    assert len(df) == 3
    assert df["sales"].isna().sum() == 1


@pytest.mark.parametrize("filename", ["data.txt", "data.json", "legacy.xls", "noext", ""])
def test_reject_unsupported_extension(filename: str) -> None:
    with pytest.raises(UnsupportedFileError):
        load_dataset(b"a,b\n1,2\n", filename)


def test_reject_oversized_file_before_parsing() -> None:
    limits = AnalyticsLimits(max_upload_size_mb=1, max_rows=1000, max_columns=20)
    oversized = b"a" * (1 * 1024 * 1024 + 1)
    with pytest.raises(FileTooLargeError):
        load_dataset(oversized, "big.csv", limits=limits)


def test_reject_empty_and_header_only_csv() -> None:
    with pytest.raises(MalformedFileError):
        load_dataset(b"", "empty.csv")

    with pytest.raises(MalformedFileError):
        load_dataset(b"   \n  \n", "blank.csv")

    with pytest.raises(MalformedFileError):
        load_dataset(b"col_a,col_b\n", "header_only.csv")


def test_reject_header_only_xlsx() -> None:
    content = _make_xlsx_bytes([["col_a", "col_b"]])
    with pytest.raises(MalformedFileError):
        load_dataset(content, "header_only.xlsx")


def test_reject_fake_xlsx_and_binary_csv() -> None:
    # Plain CSV renamed to .xlsx
    with pytest.raises(MalformedFileError):
        load_dataset(b"a,b\n1,2\n", "fake.xlsx")

    # Valid zip that is not an Excel workbook
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w") as zf:
        zf.writestr("hello.txt", "not excel")
    with pytest.raises(MalformedFileError):
        load_dataset(zip_buf.getvalue(), "not_workbook.xlsx")

    # Binary bytes renamed to .csv
    with pytest.raises(MalformedFileError):
        load_dataset(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR", "image.csv")


def test_reject_duplicate_headers_csv_and_xlsx() -> None:
    with pytest.raises(DuplicateHeaderError, match="sales"):
        load_dataset(b"region,sales,sales\nNorth,10,20\n", "dup.csv")

    xlsx_bytes = _make_xlsx_bytes([["region", "sales", "sales"], ["North", 10, 20]])
    with pytest.raises(DuplicateHeaderError, match="sales"):
        load_dataset(xlsx_bytes, "dup.xlsx")


def test_reject_empty_column_header() -> None:
    with pytest.raises(MalformedFileError):
        load_dataset(b"region,,units\nNorth,10,2\n", "blank_header.csv")


def test_reject_row_and_column_limits_csv_and_xlsx() -> None:
    limits = AnalyticsLimits(max_upload_size_mb=1, max_rows=2, max_columns=2)

    # Row limit exceeded (CSV)
    with pytest.raises(DatasetLimitError):
        load_dataset(b"a,b\n1,2\n3,4\n5,6\n", "too_many_rows.csv", limits=limits)

    # Column limit exceeded (CSV)
    with pytest.raises(DatasetLimitError):
        load_dataset(b"a,b,c\n1,2,3\n", "too_many_cols.csv", limits=limits)

    # Row limit exceeded (XLSX)
    xlsx_rows = _make_xlsx_bytes([["a", "b"], [1, 2], [3, 4], [5, 6]])
    with pytest.raises(DatasetLimitError):
        load_dataset(xlsx_rows, "too_many_rows.xlsx", limits=limits)

    # Column limit exceeded (XLSX)
    xlsx_cols = _make_xlsx_bytes([["a", "b", "c"], [1, 2, 3]])
    with pytest.raises(DatasetLimitError):
        load_dataset(xlsx_cols, "too_many_cols.xlsx", limits=limits)
