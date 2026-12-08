"""Temporary in-memory dataset session store for the single-user local MVP.

IMPORTANT MVP LIMITATIONS (SRS FR-06, NFR-03, NFR-12):
- Sessions are stored only in process memory and are LOST when the backend restarts.
- This store is UNSUITABLE for multi-worker or multi-user production deployments.
- Before any production deployment, replace this store with persistent database/object
  storage and bind every session to an authenticated user identity. A session ID alone
  must NOT act as an authorization credential in production.
"""

from __future__ import annotations

import secrets
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
from threading import Lock
from typing import Any

import pandas as pd


@dataclass(frozen=True)
class DatasetSession:
    """Immutable session record binding a session_id to its read-only dataset & overview."""

    session_id: str
    filename: str
    df: pd.DataFrame
    overview: dict[str, Any]
    created_at: datetime


class InMemorySessionStore:
    """Thread-safe bounded in-memory session store for local MVP development only."""

    def __init__(self, max_sessions: int = 50) -> None:
        if max_sessions < 1:
            raise ValueError("max_sessions must be >= 1.")
        self._max_sessions = max_sessions
        self._sessions: OrderedDict[str, DatasetSession] = OrderedDict()
        self._lock = Lock()

    def create_session(
        self,
        filename: str,
        df: pd.DataFrame,
        overview: dict[str, Any],
    ) -> DatasetSession:
        session_id = secrets.token_urlsafe(24)
        record = DatasetSession(
            session_id=session_id,
            filename=filename,
            df=df,
            overview=overview,
            created_at=datetime.now(timezone.utc),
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

    def delete_session(self, session_id: str) -> bool:
        with self._lock:
            return self._sessions.pop(session_id, None) is not None

    def clear(self) -> None:
        with self._lock:
            self._sessions.clear()

    def count(self) -> int:
        with self._lock:
            return len(self._sessions)
