"""Per-user request rate limiting."""

import threading
import time
from collections import defaultdict, deque


class RateLimiter:
    """Sliding one-minute window of requests per user.

    The state is kept in process memory, so with N replicas a user can make up to
    N times the limit. That is acceptable for cost protection at this scale; move
    the counters to a shared store if exact limits are needed.
    """

    def __init__(self, requests_per_minute: int) -> None:
        self._limit = requests_per_minute
        self._requests: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, user_id: str, now: float | None = None) -> bool:
        """Record a request and return False when the user is over the limit."""
        current = time.monotonic() if now is None else now
        window_start = current - 60.0
        with self._lock:
            timestamps = self._requests[user_id]
            while timestamps and timestamps[0] < window_start:
                timestamps.popleft()
            if len(timestamps) >= self._limit:
                return False
            timestamps.append(current)
            return True
