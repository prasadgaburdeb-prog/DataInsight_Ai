"""Temporary in-memory dataset session store for the single-user local MVP.

IMPORTANT MVP LIMITATIONS (SRS FR-06, NFR-03, NFR-12):
- Sessions are stored only in process memory and are LOST when the backend restarts.
- This store is UNSUITABLE for multi-worker or multi-user production deployments.
- Before any production deployment, replace this store with persistent database/object
  storage and bind every session to an authenticated user identity. A session ID alone
  must NOT act as an authorization credential in production.
"""

from __future__ import annotations

import copy
import secrets
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from threading import Lock
from typing import Any

import pandas as pd

from app.analytics.exceptions import ToolValidationError

DEFAULT_MAX_HISTORY = 10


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

    @property
    def is_modified(self) -> bool:
        return self.version_number > 0

    @property
    def can_undo(self) -> bool:
        return self.version_number > 0 and len(self.history) > 0


class InMemorySessionStore:
    """Thread-safe bounded in-memory session store for local MVP development only."""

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
    ) -> DatasetSession:
        session_id = secrets.token_urlsafe(24)
        original_df = df.copy(deep=True)
        original_overview = copy.deepcopy(overview)
        record = DatasetSession(
            session_id=session_id,
            filename=filename,
            df=original_df.copy(deep=True),
            overview=copy.deepcopy(original_overview),
            created_at=datetime.now(timezone.utc),
            original_df=original_df,
            original_overview=original_overview,
            version_number=0,
            history=(),
            applied_steps=(),
        )
        with self._lock:
            self._sessions[session_id] = record
            self._sessions.move_to_end(session_id)
            while len(self._sessions) > self._max_sessions:
                self._sessions.popitem(last=False)
        return record

    def get_session(self, session_id: str) -> DatasetSession | None:
        if not session_id or not isinstance(session_id, str):
            return None
        with self._lock:
            session = self._sessions.get(session_id)
            if session is not None:
                self._sessions.move_to_end(session_id)
            return session

    def apply_transformation(
        self,
        session_id: str,
        new_df: pd.DataFrame,
        new_overview: dict[str, Any],
        description: str,
    ) -> DatasetSession | None:
        """Push the current active version onto the undo stack and activate ``new_df``."""
        if not session_id or not isinstance(session_id, str):
            return None
        with self._lock:
            current = self._sessions.get(session_id)
            if current is None:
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
            )
            self._sessions[session_id] = updated
            self._sessions.move_to_end(session_id)
            return updated

    def undo_transformation(self, session_id: str) -> DatasetSession | None:
        """Revert the session to the most recent version in its undo history."""
        if not session_id or not isinstance(session_id, str):
            return None
        with self._lock:
            current = self._sessions.get(session_id)
            if current is None:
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
            )
            self._sessions[session_id] = reverted
            self._sessions.move_to_end(session_id)
            return reverted

    def reset_to_original(self, session_id: str) -> DatasetSession | None:
        """Restore the session's active dataset to the untouched original upload."""
        if not session_id or not isinstance(session_id, str):
            return None
        with self._lock:
            current = self._sessions.get(session_id)
            if current is None:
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
            )
            self._sessions[session_id] = restored
            self._sessions.move_to_end(session_id)
            return restored

    def delete_session(self, session_id: str) -> bool:
        with self._lock:
            return self._sessions.pop(session_id, None) is not None

    def clear(self) -> None:
        with self._lock:
            self._sessions.clear()

    def count(self) -> int:
        with self._lock:
            return len(self._sessions)
