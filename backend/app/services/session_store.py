"""Dataset session stores: SQLite+disk PersistentSessionStore and local InMemorySessionStore.

PersistentSessionStore (SRS FR-06, NFR-03, NFR-12) persists dataset metadata in SQLite
via SQLAlchemy 2.0 and stores DataFrame snapshots on disk using strict JSON + explicit
dtype metadata (never pickle), enforcing per-user ownership and retention expiry.
"""

from __future__ import annotations

from collections import OrderedDict
import copy
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import secrets
import shutil
from threading import Lock
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy import desc, select
from sqlalchemy.orm import Session, sessionmaker

from app.analytics.exceptions import ToolValidationError
from app.services.database import (
    DatasetSessionRecord,
    DatasetVersionRecord,
    ensure_utc,
    utc_now,
)

DEFAULT_MAX_HISTORY = 10
_SPECIAL_KEY = "__di_special__"


@dataclass(frozen=True)
class DatasetVersion:
    """Immutable snapshot of a previous dataset version for undo support (FR-08)."""

    df: pd.DataFrame
    overview: dict[str, Any]
    description: str
    version_number: int


@dataclass(frozen=True)
class DatasetSession:
    """Immutable session record binding a session_id to its dataset versions & overviews.

    ``original_df`` and ``original_overview`` are strictly preserved and never mutated.
    ``df`` and ``overview`` always represent the active version so existing endpoints
    (``/api/dataset/{id}`` and ``/api/chat``) work transparently.
    """

    session_id: str
    filename: str
    df: pd.DataFrame
    overview: dict[str, Any]
    created_at: datetime
    original_df: pd.DataFrame
    original_overview: dict[str, Any]
    version_number: int = 0
    history: tuple[DatasetVersion, ...] = field(default_factory=tuple)
    applied_steps: tuple[str, ...] = field(default_factory=tuple)
    owner_id: int | None = None
    expires_at: datetime | None = None

    @property
    def is_modified(self) -> bool:
        return self.version_number > 0

    @property
    def can_undo(self) -> bool:
        return self.version_number > 0 and len(self.history) > 0


# ---------------------------------------------------------------------------
# Safe DataFrame JSON + dtype serialization (NEVER pickle)
# ---------------------------------------------------------------------------


def _encode_scalar(val: Any) -> Any:
    if val is None:
        return None
    if isinstance(val, (bool, np.bool_)):
        return bool(val)
    if isinstance(val, (int, np.integer)):
        return int(val)
    if isinstance(val, (float, np.floating)):
        fval = float(val)
        if math.isnan(fval):
            return {_SPECIAL_KEY: "NaN"}
        if math.isinf(fval):
            return {_SPECIAL_KEY: "Inf" if fval > 0 else "-Inf"}
        return fval
    if isinstance(val, (pd.Timestamp, datetime)):
        if pd.isna(val):
            return {_SPECIAL_KEY: "NaT"}
        return {_SPECIAL_KEY: "datetime", "value": val.isoformat()}
    try:
        if pd.isna(val):
            return {_SPECIAL_KEY: "NA"}
    except (TypeError, ValueError):
        pass
    if isinstance(val, str):
        return val
    return str(val)


def _decode_scalar(val: Any) -> Any:
    if isinstance(val, dict) and _SPECIAL_KEY in val:
        kind = val[_SPECIAL_KEY]
        if kind == "NaN":
            return float("nan")
        if kind == "Inf":
            return float("inf")
        if kind == "-Inf":
            return float("-inf")
        if kind == "NaT":
            return pd.NaT
        if kind == "NA":
            return pd.NA
        if kind == "datetime":
            return pd.Timestamp(val["value"])
    return val


def _serialize_series(series: pd.Series) -> tuple[str, list[Any]]:
    dtype = series.dtype
    dtype_str = str(dtype)

    if pd.api.types.is_datetime64_any_dtype(dtype):
        values = [None if pd.isna(v) else pd.Timestamp(v).isoformat() for v in series.tolist()]
        return dtype_str, values

    if pd.api.types.is_bool_dtype(dtype):
        values = [None if pd.isna(v) else bool(v) for v in series.tolist()]
        return dtype_str, values

    if pd.api.types.is_integer_dtype(dtype):
        values = [None if pd.isna(v) else int(v) for v in series.tolist()]
        return dtype_str, values

    if pd.api.types.is_float_dtype(dtype):
        encoded: list[Any] = []
        for v in series.tolist():
            if pd.isna(v):
                encoded.append({_SPECIAL_KEY: "NaN"})
            else:
                fval = float(v)
                if math.isnan(fval):
                    encoded.append({_SPECIAL_KEY: "NaN"})
                elif math.isinf(fval):
                    encoded.append({_SPECIAL_KEY: "Inf" if fval > 0 else "-Inf"})
                else:
                    encoded.append(fval)
        return dtype_str, encoded

    if pd.api.types.is_string_dtype(dtype) and dtype != object:
        values = [None if pd.isna(v) else str(v) for v in series.tolist()]
        return dtype_str, values

    # Object or mixed-type columns
    return dtype_str, [_encode_scalar(v) for v in series.tolist()]


def _deserialize_series(values: list[Any], dtype_str: str, index: pd.Index) -> pd.Series:
    if dtype_str.startswith("datetime64"):
        parsed = pd.to_datetime(values, format="ISO8601", errors="coerce")
        series = pd.Series(parsed, index=index)
        try:
            series = series.astype(dtype_str)
        except (TypeError, ValueError):
            pass
        return series

    if dtype_str in ("float64", "float32", "float16", "Float64", "Float32"):
        decoded = [_decode_scalar(v) for v in values]
        return pd.Series(decoded, index=index, dtype=dtype_str)

    if dtype_str in ("int64", "int32", "int16", "int8", "uint64", "uint32", "uint16", "uint8"):
        return pd.Series(values, index=index, dtype=dtype_str)

    if dtype_str in ("Int64", "Int32", "Int16", "Int8", "UInt64", "UInt32", "UInt16", "UInt8"):
        return pd.Series(values, index=index, dtype=dtype_str)

    if dtype_str in ("bool", "boolean"):
        return pd.Series(values, index=index, dtype=dtype_str)

    if dtype_str in ("str", "string", "string[python]", "string[pyarrow]"):
        try:
            return pd.Series(values, index=index, dtype=dtype_str)
        except (TypeError, ValueError):
            return pd.Series(values, index=index, dtype="str")

    decoded_obj = [_decode_scalar(v) for v in values]
    try:
        return pd.Series(decoded_obj, index=index, dtype=dtype_str)
    except (TypeError, ValueError):
        return pd.Series(decoded_obj, index=index, dtype="object")


def serialize_dataframe_to_json(df: pd.DataFrame) -> str:
    """Serialize a DataFrame to strict RFC-8259 JSON with explicit dtype metadata."""
    columns = [str(col) for col in df.columns.tolist()]
    dtypes: dict[str, str] = {}
    data: dict[str, list[Any]] = {}

    for col_raw, col_name in zip(df.columns.tolist(), columns):
        dtype_str, col_values = _serialize_series(df[col_raw])
        dtypes[col_name] = dtype_str
        data[col_name] = col_values

    index_dtype = str(df.index.dtype)
    index_values = [_encode_scalar(v) for v in df.index.tolist()]

    payload = {
        "schema_version": 1,
        "columns": columns,
        "dtypes": dtypes,
        "index_dtype": index_dtype,
        "index": index_values,
        "data": data,
    }
    return json.dumps(payload, allow_nan=False)


def deserialize_dataframe_from_json(raw_json: str) -> pd.DataFrame:
    """Reconstruct a DataFrame from strict JSON + explicit dtype metadata."""
    payload = json.loads(raw_json)
    columns: list[str] = payload["columns"]
    dtypes: dict[str, str] = payload["dtypes"]
    data: dict[str, list[Any]] = payload["data"]

    raw_index = [_decode_scalar(v) for v in payload.get("index", [])]
    index_dtype = payload.get("index_dtype")
    try:
        index = pd.Index(raw_index, dtype=index_dtype) if index_dtype else pd.Index(raw_index)
    except (TypeError, ValueError):
        index = pd.Index(raw_index)

    series_map: dict[str, pd.Series] = {}
    for col in columns:
        series_map[col] = _deserialize_series(data[col], dtypes[col], index=index)

    return pd.DataFrame(series_map, index=index, columns=columns)


def _write_text_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + f".{secrets.token_hex(4)}.tmp")
    try:
        tmp_path.write_text(content, encoding="utf-8")
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# In-memory session store (kept intact for unit tests and local dev)
# ---------------------------------------------------------------------------


class InMemorySessionStore:
    """Thread-safe bounded in-memory session store for local development and unit tests."""

    def __init__(
        self,
        max_sessions: int = 50,
        max_history: int = DEFAULT_MAX_HISTORY,
    ) -> None:
        if max_sessions < 1:
            raise ValueError("max_sessions must be >= 1.")
        if max_history < 1:
            raise ValueError("max_history must be >= 1.")
        self._max_sessions = max_sessions
        self._max_history = max_history
        self._sessions: OrderedDict[str, DatasetSession] = OrderedDict()
        self._lock = Lock()

    def create_session(
        self,
        filename: str,
        df: pd.DataFrame,
        overview: dict[str, Any],
        owner_id: int | None = None,
    ) -> DatasetSession:
        session_id = secrets.token_urlsafe(24)
        original_df = df.copy(deep=True)
        original_overview = copy.deepcopy(overview)
        now = datetime.now(timezone.utc)
        record = DatasetSession(
            session_id=session_id,
            filename=filename,
            df=original_df.copy(deep=True),
            overview=copy.deepcopy(original_overview),
            created_at=now,
            original_df=original_df,
            original_overview=original_overview,
            version_number=0,
            history=(),
            applied_steps=(),
            owner_id=owner_id,
            expires_at=None,
        )
        with self._lock:
            self._sessions[session_id] = record
            self._sessions.move_to_end(session_id)
            while len(self._sessions) > self._max_sessions:
                self._sessions.popitem(last=False)
        return record

    def session_exists(self, session_id: str) -> bool:
        if not session_id or not isinstance(session_id, str):
            return False
        with self._lock:
            return session_id in self._sessions

    def get_session(
        self,
        session_id: str,
        owner_id: int | None = None,
    ) -> DatasetSession | None:
        if not session_id or not isinstance(session_id, str):
            return None
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                return None
            if owner_id is not None and session.owner_id != owner_id:
                return None
            self._sessions.move_to_end(session_id)
            return session

    def apply_transformation(
        self,
        session_id: str,
        new_df: pd.DataFrame,
        new_overview: dict[str, Any],
        description: str,
        owner_id: int | None = None,
    ) -> DatasetSession | None:
        """Push the current active version onto the undo stack and activate ``new_df``."""
        if not session_id or not isinstance(session_id, str):
            return None
        with self._lock:
            current = self._sessions.get(session_id)
            if current is None:
                return None
            if owner_id is not None and current.owner_id != owner_id:
                return None

            previous_snapshot = DatasetVersion(
                df=current.df,
                overview=current.overview,
                description=current.applied_steps[-1] if current.applied_steps else "Original dataset",
                version_number=current.version_number,
            )
            updated_history = (*current.history, previous_snapshot)[-self._max_history :]
            updated_steps = (*current.applied_steps, description)

            updated = DatasetSession(
                session_id=current.session_id,
                filename=current.filename,
                df=new_df.copy(deep=True),
                overview=copy.deepcopy(new_overview),
                created_at=current.created_at,
                original_df=current.original_df,
                original_overview=current.original_overview,
                version_number=current.version_number + 1,
                history=updated_history,
                applied_steps=updated_steps,
                owner_id=current.owner_id,
                expires_at=current.expires_at,
            )
            self._sessions[session_id] = updated
            self._sessions.move_to_end(session_id)
            return updated

    def undo_transformation(
        self,
        session_id: str,
        owner_id: int | None = None,
    ) -> DatasetSession | None:
        """Revert the session to the most recent version in its undo history."""
        if not session_id or not isinstance(session_id, str):
            return None
        with self._lock:
            current = self._sessions.get(session_id)
            if current is None:
                return None
            if owner_id is not None and current.owner_id != owner_id:
                return None

            if not current.can_undo:
                raise ToolValidationError(
                    "Cannot undo: dataset is already at the original version or undo history is empty."
                )

            previous = current.history[-1]
            remaining_history = current.history[:-1]
            remaining_steps = current.applied_steps[:-1]

            reverted = DatasetSession(
                session_id=current.session_id,
                filename=current.filename,
                df=previous.df.copy(deep=True),
                overview=copy.deepcopy(previous.overview),
                created_at=current.created_at,
                original_df=current.original_df,
                original_overview=current.original_overview,
                version_number=previous.version_number,
                history=remaining_history,
                applied_steps=remaining_steps,
                owner_id=current.owner_id,
                expires_at=current.expires_at,
            )
            self._sessions[session_id] = reverted
            self._sessions.move_to_end(session_id)
            return reverted

    def reset_to_original(
        self,
        session_id: str,
        owner_id: int | None = None,
    ) -> DatasetSession | None:
        """Restore the session's active dataset to the untouched original upload."""
        if not session_id or not isinstance(session_id, str):
            return None
        with self._lock:
            current = self._sessions.get(session_id)
            if current is None:
                return None
            if owner_id is not None and current.owner_id != owner_id:
                return None

            restored = DatasetSession(
                session_id=current.session_id,
                filename=current.filename,
                df=current.original_df.copy(deep=True),
                overview=copy.deepcopy(current.original_overview),
                created_at=current.created_at,
                original_df=current.original_df,
                original_overview=current.original_overview,
                version_number=0,
                history=(),
                applied_steps=(),
                owner_id=current.owner_id,
                expires_at=current.expires_at,
            )
            self._sessions[session_id] = restored
            self._sessions.move_to_end(session_id)
            return restored

    def list_sessions(self, owner_id: int | None = None) -> list[dict[str, Any]]:
        with self._lock:
            items: list[dict[str, Any]] = []
            for session in reversed(self._sessions.values()):
                if owner_id is not None and session.owner_id != owner_id:
                    continue
                items.append(
                    {
                        "session_id": session.session_id,
                        "filename": session.filename,
                        "version_number": session.version_number,
                        "row_count": int(session.overview.get("row_count", len(session.df))),
                        "column_count": int(session.overview.get("column_count", len(session.df.columns))),
                        "created_at": session.created_at.isoformat(),
                        "expires_at": session.expires_at.isoformat() if session.expires_at else None,
                    }
                )
            return items

    def delete_session(
        self,
        session_id: str,
        owner_id: int | None = None,
    ) -> bool:
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                return False
            if owner_id is not None and session.owner_id != owner_id:
                return False
            del self._sessions[session_id]
            return True

    def purge_expired_sessions(self, now: datetime | None = None) -> int:
        cutoff = now or utc_now()
        with self._lock:
            expired_ids = [
                sid
                for sid, sess in self._sessions.items()
                if sess.expires_at is not None and ensure_utc(sess.expires_at) <= cutoff
            ]
            for sid in expired_ids:
                del self._sessions[sid]
            return len(expired_ids)

    def clear(self) -> None:
        with self._lock:
            self._sessions.clear()

    def count(self) -> int:
        with self._lock:
            return len(self._sessions)


# ---------------------------------------------------------------------------
# Persistent SQLite + disk session store (SRS FR-06, NFR-03, NFR-12)
# ---------------------------------------------------------------------------


class PersistentSessionStore:
    """SQLAlchemy-backed persistent session store with safe JSON+dtype disk snapshots."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        storage_dir: str | Path,
        retention_hours: int = 24,
        max_history: int = DEFAULT_MAX_HISTORY,
    ) -> None:
        if retention_hours < 1:
            raise ValueError("retention_hours must be >= 1.")
        if max_history < 1:
            raise ValueError("max_history must be >= 1.")
        self._session_factory = session_factory
        self._storage_dir = Path(storage_dir).resolve()
        self._storage_dir.mkdir(parents=True, exist_ok=True)
        self._retention_hours = retention_hours
        self._max_history = max_history
        self._lock = Lock()

    def _safe_resolve_path(self, rel_path: str) -> Path:
        candidate = (self._storage_dir / rel_path).resolve()
        if not candidate.is_relative_to(self._storage_dir):
            raise ValueError("Invalid session storage path outside storage_dir.")
        return candidate

    def _session_dir(self, session_id: str) -> Path:
        return self._safe_resolve_path(session_id)

    def _write_snapshot(self, session_id: str, label: str, df: pd.DataFrame) -> str:
        filename = f"{label}_{secrets.token_hex(6)}.json"
        rel_path = f"{session_id}/{filename}"
        full_path = self._safe_resolve_path(rel_path)
        _write_text_atomic(full_path, serialize_dataframe_to_json(df))
        return rel_path

    def _read_snapshot(self, rel_path: str) -> pd.DataFrame:
        full_path = self._safe_resolve_path(rel_path)
        return deserialize_dataframe_from_json(full_path.read_text(encoding="utf-8"))

    def _remove_snapshot_file(self, rel_path: str) -> None:
        try:
            full_path = self._safe_resolve_path(rel_path)
            full_path.unlink(missing_ok=True)
        except ValueError:
            pass

    def _remove_session_dir(self, session_id: str) -> None:
        try:
            session_dir = self._session_dir(session_id)
            if session_dir.exists():
                shutil.rmtree(session_dir, ignore_errors=True)
        except ValueError:
            pass

    def _hydrate_session(
        self,
        record: DatasetSessionRecord,
        versions: list[DatasetVersionRecord],
    ) -> DatasetSession | None:
        original_rec = next((v for v in versions if v.role == "original"), None)
        active_rec = next((v for v in versions if v.role == "active"), None)
        if original_rec is None or active_rec is None:
            return None

        history_recs = sorted(
            (v for v in versions if v.role == "history"),
            key=lambda v: (v.history_index if v.history_index is not None else v.id),
        )

        original_df = self._read_snapshot(original_rec.data_path)
        original_overview = json.loads(original_rec.overview_json)

        if active_rec.data_path == original_rec.data_path:
            active_df = original_df.copy(deep=True)
            active_overview = copy.deepcopy(original_overview)
        else:
            active_df = self._read_snapshot(active_rec.data_path)
            active_overview = json.loads(active_rec.overview_json)

        history_items: list[DatasetVersion] = []
        for hrec in history_recs:
            hdf = self._read_snapshot(hrec.data_path)
            hoverview = json.loads(hrec.overview_json)
            history_items.append(
                DatasetVersion(
                    df=hdf,
                    overview=hoverview,
                    description=hrec.description,
                    version_number=hrec.version_number,
                )
            )

        applied_steps = tuple(json.loads(record.applied_steps_json))
        return DatasetSession(
            session_id=record.session_id,
            filename=record.filename,
            df=active_df,
            overview=active_overview,
            created_at=ensure_utc(record.created_at),
            original_df=original_df,
            original_overview=original_overview,
            version_number=record.active_version_number,
            history=tuple(history_items),
            applied_steps=applied_steps,
            owner_id=record.owner_id,
            expires_at=ensure_utc(record.expires_at),
        )

    def create_session(
        self,
        filename: str,
        df: pd.DataFrame,
        overview: dict[str, Any],
        owner_id: int | None = None,
    ) -> DatasetSession:
        if owner_id is None:
            raise ValueError("PersistentSessionStore requires an authenticated owner_id.")

        session_id = secrets.token_urlsafe(24)
        now = utc_now()
        expires_at = now + timedelta(hours=self._retention_hours)
        original_df = df.copy(deep=True)
        original_overview = copy.deepcopy(overview)
        overview_json = json.dumps(original_overview)

        with self._lock:
            original_path = self._write_snapshot(session_id, "original_v0", original_df)
            active_path = self._write_snapshot(session_id, "active_v0", original_df)

            try:
                with self._session_factory() as db:
                    session_rec = DatasetSessionRecord(
                        session_id=session_id,
                        owner_id=owner_id,
                        filename=filename,
                        active_version_number=0,
                        applied_steps_json="[]",
                        row_count=int(original_overview.get("row_count", len(original_df))),
                        column_count=int(original_overview.get("column_count", len(original_df.columns))),
                        created_at=now,
                        expires_at=expires_at,
                    )
                    db.add(session_rec)
                    db.flush()

                    db.add(
                        DatasetVersionRecord(
                            session_id=session_id,
                            version_number=0,
                            role="original",
                            history_index=None,
                            description="Original dataset",
                            data_path=original_path,
                            overview_json=overview_json,
                            created_at=now,
                        )
                    )
                    db.add(
                        DatasetVersionRecord(
                            session_id=session_id,
                            version_number=0,
                            role="active",
                            history_index=None,
                            description="Original dataset",
                            data_path=active_path,
                            overview_json=overview_json,
                            created_at=now,
                        )
                    )
                    db.commit()
            except Exception:
                self._remove_session_dir(session_id)
                raise

        return DatasetSession(
            session_id=session_id,
            filename=filename,
            df=original_df.copy(deep=True),
            overview=copy.deepcopy(original_overview),
            created_at=now,
            original_df=original_df,
            original_overview=original_overview,
            version_number=0,
            history=(),
            applied_steps=(),
            owner_id=owner_id,
            expires_at=expires_at,
        )

    def session_exists(self, session_id: str) -> bool:
        if not session_id or not isinstance(session_id, str):
            return False
        now = utc_now()
        with self._session_factory() as db:
            rec = db.get(DatasetSessionRecord, session_id)
            if rec is None:
                return False
            return ensure_utc(rec.expires_at) > now

    def get_session(
        self,
        session_id: str,
        owner_id: int | None = None,
    ) -> DatasetSession | None:
        if not session_id or not isinstance(session_id, str):
            return None
        now = utc_now()

        with self._lock:
            with self._session_factory() as db:
                rec = db.get(DatasetSessionRecord, session_id)
                if rec is None:
                    return None
                if ensure_utc(rec.expires_at) <= now:
                    return None
                if owner_id is not None and rec.owner_id != owner_id:
                    return None

                versions = list(
                    db.scalars(
                        select(DatasetVersionRecord).where(
                            DatasetVersionRecord.session_id == session_id
                        )
                    ).all()
                )
                return self._hydrate_session(rec, versions)

    def apply_transformation(
        self,
        session_id: str,
        new_df: pd.DataFrame,
        new_overview: dict[str, Any],
        description: str,
        owner_id: int | None = None,
    ) -> DatasetSession | None:
        if not session_id or not isinstance(session_id, str):
            return None
        now = utc_now()
        files_to_remove: list[str] = []

        with self._lock:
            with self._session_factory() as db:
                rec = db.get(DatasetSessionRecord, session_id)
                if rec is None or ensure_utc(rec.expires_at) <= now:
                    return None
                if owner_id is not None and rec.owner_id != owner_id:
                    return None

                versions = list(
                    db.scalars(
                        select(DatasetVersionRecord).where(
                            DatasetVersionRecord.session_id == session_id
                        )
                    ).all()
                )
                active_rec = next((v for v in versions if v.role == "active"), None)
                if active_rec is None:
                    return None

                history_recs = sorted(
                    (v for v in versions if v.role == "history"),
                    key=lambda v: (v.history_index if v.history_index is not None else v.id),
                )
                next_history_idx = (
                    max((v.history_index or 0) for v in history_recs) + 1
                    if history_recs
                    else 0
                )

                applied_steps: list[str] = json.loads(rec.applied_steps_json)

                # Demote current active record into history
                active_rec.role = "history"
                active_rec.history_index = next_history_idx
                active_rec.description = applied_steps[-1] if applied_steps else "Original dataset"
                history_recs.append(active_rec)

                # Trim oldest history entries beyond max_history
                while len(history_recs) > self._max_history:
                    oldest = history_recs.pop(0)
                    files_to_remove.append(oldest.data_path)
                    db.delete(oldest)

                new_version_num = rec.active_version_number + 1
                new_active_path = self._write_snapshot(session_id, f"active_v{new_version_num}", new_df)
                new_overview_json = json.dumps(new_overview)

                new_active_rec = DatasetVersionRecord(
                    session_id=session_id,
                    version_number=new_version_num,
                    role="active",
                    history_index=None,
                    description=description,
                    data_path=new_active_path,
                    overview_json=new_overview_json,
                    created_at=now,
                )
                db.add(new_active_rec)

                applied_steps.append(description)
                rec.active_version_number = new_version_num
                rec.applied_steps_json = json.dumps(applied_steps)
                rec.row_count = int(new_overview.get("row_count", len(new_df)))
                rec.column_count = int(new_overview.get("column_count", len(new_df.columns)))
                db.commit()

                updated_versions = list(
                    db.scalars(
                        select(DatasetVersionRecord).where(
                            DatasetVersionRecord.session_id == session_id
                        )
                    ).all()
                )
                result = self._hydrate_session(rec, updated_versions)

            for path in files_to_remove:
                self._remove_snapshot_file(path)

            return result

    def undo_transformation(
        self,
        session_id: str,
        owner_id: int | None = None,
    ) -> DatasetSession | None:
        if not session_id or not isinstance(session_id, str):
            return None
        now = utc_now()
        files_to_remove: list[str] = []

        with self._lock:
            with self._session_factory() as db:
                rec = db.get(DatasetSessionRecord, session_id)
                if rec is None or ensure_utc(rec.expires_at) <= now:
                    return None
                if owner_id is not None and rec.owner_id != owner_id:
                    return None

                versions = list(
                    db.scalars(
                        select(DatasetVersionRecord).where(
                            DatasetVersionRecord.session_id == session_id
                        )
                    ).all()
                )
                active_rec = next((v for v in versions if v.role == "active"), None)
                history_recs = sorted(
                    (v for v in versions if v.role == "history"),
                    key=lambda v: (v.history_index if v.history_index is not None else v.id),
                )

                if rec.active_version_number <= 0 or not history_recs or active_rec is None:
                    raise ToolValidationError(
                        "Cannot undo: dataset is already at the original version or undo history is empty."
                    )

                previous_rec = history_recs[-1]
                files_to_remove.append(active_rec.data_path)
                db.delete(active_rec)

                previous_rec.role = "active"
                previous_rec.history_index = None

                applied_steps: list[str] = json.loads(rec.applied_steps_json)
                if applied_steps:
                    applied_steps.pop()

                prev_overview = json.loads(previous_rec.overview_json)
                rec.active_version_number = previous_rec.version_number
                rec.applied_steps_json = json.dumps(applied_steps)
                rec.row_count = int(prev_overview.get("row_count", 0))
                rec.column_count = int(prev_overview.get("column_count", 0))
                db.commit()

                updated_versions = list(
                    db.scalars(
                        select(DatasetVersionRecord).where(
                            DatasetVersionRecord.session_id == session_id
                        )
                    ).all()
                )
                result = self._hydrate_session(rec, updated_versions)

            for path in files_to_remove:
                self._remove_snapshot_file(path)

            return result

    def reset_to_original(
        self,
        session_id: str,
        owner_id: int | None = None,
    ) -> DatasetSession | None:
        if not session_id or not isinstance(session_id, str):
            return None
        now = utc_now()
        files_to_remove: list[str] = []

        with self._lock:
            with self._session_factory() as db:
                rec = db.get(DatasetSessionRecord, session_id)
                if rec is None or ensure_utc(rec.expires_at) <= now:
                    return None
                if owner_id is not None and rec.owner_id != owner_id:
                    return None

                versions = list(
                    db.scalars(
                        select(DatasetVersionRecord).where(
                            DatasetVersionRecord.session_id == session_id
                        )
                    ).all()
                )
                original_rec = next((v for v in versions if v.role == "original"), None)
                if original_rec is None:
                    return None

                for ver in versions:
                    if ver.role in ("active", "history"):
                        if ver.data_path != original_rec.data_path:
                            files_to_remove.append(ver.data_path)
                        db.delete(ver)

                original_df = self._read_snapshot(original_rec.data_path)
                new_active_path = self._write_snapshot(session_id, "active_v0", original_df)
                original_overview = json.loads(original_rec.overview_json)

                db.add(
                    DatasetVersionRecord(
                        session_id=session_id,
                        version_number=0,
                        role="active",
                        history_index=None,
                        description="Original dataset",
                        data_path=new_active_path,
                        overview_json=original_rec.overview_json,
                        created_at=now,
                    )
                )

                rec.active_version_number = 0
                rec.applied_steps_json = "[]"
                rec.row_count = int(original_overview.get("row_count", len(original_df)))
                rec.column_count = int(original_overview.get("column_count", len(original_df.columns)))
                db.commit()

                updated_versions = list(
                    db.scalars(
                        select(DatasetVersionRecord).where(
                            DatasetVersionRecord.session_id == session_id
                        )
                    ).all()
                )
                result = self._hydrate_session(rec, updated_versions)

            for path in files_to_remove:
                self._remove_snapshot_file(path)

            return result

    def list_sessions(self, owner_id: int | None = None) -> list[dict[str, Any]]:
        now = utc_now()
        with self._session_factory() as db:
            stmt = select(DatasetSessionRecord).order_by(desc(DatasetSessionRecord.created_at))
            if owner_id is not None:
                stmt = stmt.where(DatasetSessionRecord.owner_id == owner_id)
            records = db.scalars(stmt).all()

            items: list[dict[str, Any]] = []
            for rec in records:
                if ensure_utc(rec.expires_at) <= now:
                    continue
                items.append(
                    {
                        "session_id": rec.session_id,
                        "filename": rec.filename,
                        "version_number": rec.active_version_number,
                        "row_count": rec.row_count,
                        "column_count": rec.column_count,
                        "created_at": ensure_utc(rec.created_at).isoformat(),
                        "expires_at": ensure_utc(rec.expires_at).isoformat(),
                    }
                )
            return items

    def delete_session(
        self,
        session_id: str,
        owner_id: int | None = None,
    ) -> bool:
        if not session_id or not isinstance(session_id, str):
            return False

        with self._lock:
            with self._session_factory() as db:
                rec = db.get(DatasetSessionRecord, session_id)
                if rec is None:
                    return False
                if owner_id is not None and rec.owner_id != owner_id:
                    return False
                db.delete(rec)
                db.commit()

            self._remove_session_dir(session_id)
            return True

    def purge_expired_sessions(self, now: datetime | None = None) -> int:
        cutoff = ensure_utc(now) if now is not None else utc_now()
        purged_ids: list[str] = []

        with self._lock:
            with self._session_factory() as db:
                records = db.scalars(select(DatasetSessionRecord)).all()
                for rec in records:
                    if ensure_utc(rec.expires_at) <= cutoff:
                        purged_ids.append(rec.session_id)
                        db.delete(rec)
                if purged_ids:
                    db.commit()

            for sid in purged_ids:
                self._remove_session_dir(sid)

            return len(purged_ids)

    def count(self) -> int:
        with self._session_factory() as db:
            return len(db.scalars(select(DatasetSessionRecord.session_id)).all())
