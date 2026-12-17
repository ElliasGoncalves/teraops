"""In-memory sliding-window rate limiter.

TeraOps runs a single API process, so in-memory state is enough. Limits reset on restart, which is
acceptable for a login throttle (see docs/decisions.md).
"""

from __future__ import annotations

import math
import time
from collections import deque
from collections.abc import Callable

from ..envelope import ApiError


class RateLimiter:
    def __init__(self, limit: int, window_seconds: float, clock: Callable[[], float] = time.monotonic) -> None:
        self.limit = limit
        self.window = window_seconds
        self.clock = clock
        self._hits: dict[str, deque[float]] = {}

    def _prune(self, key: str) -> deque[float]:
        q = self._hits.setdefault(key, deque())
        cutoff = self.clock() - self.window
        while q and q[0] <= cutoff:
            q.popleft()
        return q

    def retry_after(self, key: str) -> int:
        q = self._prune(key)
        if len(q) < self.limit:
            return 0
        return max(1, math.ceil(q[0] + self.window - self.clock()))

    def check(self, key: str) -> None:
        """Raise RATE_LIMITED if the key is over its limit (does not record a hit)."""
        wait = self.retry_after(key)
        if wait:
            raise ApiError("RATE_LIMITED", headers={"Retry-After": str(wait)})

    def hit(self, key: str) -> None:
        self._prune(key).append(self.clock())

    def reset(self, key: str) -> None:
        self._hits.pop(key, None)

    def clear(self) -> None:
        self._hits.clear()


# Every login attempt per client address; failed attempts per username; step-up failures per user.
login_ip = RateLimiter(limit=10, window_seconds=300)
login_user = RateLimiter(limit=5, window_seconds=900)
step_up_user = RateLimiter(limit=5, window_seconds=900)
pairing_ip = RateLimiter(limit=20, window_seconds=300)


def reset_all() -> None:
    for limiter in (login_ip, login_user, step_up_user, pairing_ip):
        limiter.clear()
