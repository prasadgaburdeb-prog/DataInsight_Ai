"""Thread-safe in-memory sliding-window rate limiter for API abuse protection."""

from __future__ import annotations

from collections import deque
import math
from threading import Lock
import time
from typing import Callable


class RateLimitExceededError(Exception):
    """Raised when a caller exceeds the configured request rate limit."""

    error_code = "RATE_LIMIT_EXCEEDED"

    def __init__(self, message: str, retry_after_seconds: int) -> None:
        super().__init__(message)
        self.message = message
        self.retry_after_seconds = max(1, int(retry_after_seconds))


class SlidingWindowRateLimiter:
    """Thread-safe sliding-window rate limiter keyed by (bucket, key)."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = Lock()
        self._events: dict[tuple[str, str], deque[float]] = {}

    def check_and_record(
        self,
        bucket: str,
        key: str,
        limit: int,
        window_seconds: int,
    ) -> int | None:
        """Check whether a request is allowed and record it if so.

        Returns ``None`` when the request is allowed, or ``retry_after_seconds``
        (integer >= 1) when the limit has been exceeded.
        """
        if limit < 1:
            raise ValueError("limit must be >= 1.")
        if window_seconds < 1:
            raise ValueError("window_seconds must be >= 1.")

        now = self._clock()
        cutoff = now - window_seconds
        composite_key = (bucket, key)

        with self._lock:
            timestamps = self._events.get(composite_key)
            if timestamps is None:
                timestamps = deque()
                self._events[composite_key] = timestamps

            while timestamps and timestamps[0] <= cutoff:
                timestamps.popleft()

            if len(timestamps) >= limit:
                oldest = timestamps[0]
                remaining = window_seconds - (now - oldest)
                return max(1, math.ceil(remaining))

            timestamps.append(now)
            return None

    def reset(self) -> None:
        """Clear all recorded rate-limit windows."""
        with self._lock:
            self._events.clear()
