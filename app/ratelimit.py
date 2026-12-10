"""In-process rate limiting.

Two guards protect the model budget of a public deployment:

* a sliding window per client, so one visitor cannot hammer the API, and
* a global daily cap, so total spend is bounded no matter how many visitors.

State lives in memory, so limits are per container instance. That is a
deliberate trade-off for a single-service deployment: no extra infrastructure,
and the instance count is itself capped (see ``infra/terraform``).
"""

from __future__ import annotations

import time
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class Decision:
    allowed: bool
    retry_after: int = 0  # seconds until the next request would be accepted


class SlidingWindowLimiter:
    def __init__(
        self, limit: int, window_seconds: int, clock: Callable[[], float] = time.monotonic
    ):
        self.limit = limit
        self.window = window_seconds
        self._clock = clock
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str) -> Decision:
        """Record a request for ``key`` and say whether it is within the limit."""
        if self.limit <= 0:  # 0 disables the limiter
            return Decision(True)
        now = self._clock()
        hits = self._hits[key]
        while hits and now - hits[0] >= self.window:
            hits.popleft()
        if len(hits) >= self.limit:
            return Decision(False, max(1, int(self.window - (now - hits[0])) + 1))
        hits.append(now)
        self._prune(now)
        return Decision(True)

    def _prune(self, now: float) -> None:
        # Keep the table from growing without bound under many distinct clients.
        if len(self._hits) < 10_000:
            return
        for key in [k for k, v in self._hits.items() if not v or now - v[-1] >= self.window]:
            del self._hits[key]


class DailyCap:
    """A counter that resets when the UTC day changes."""

    def __init__(self, cap: int, clock: Callable[[], float] = time.time):
        self.cap = cap
        self._clock = clock
        self._day = -1
        self._count = 0

    def check(self) -> Decision:
        if self.cap <= 0:
            return Decision(True)
        now = self._clock()
        day = int(now // 86_400)
        if day != self._day:
            self._day, self._count = day, 0
        if self._count >= self.cap:
            return Decision(False, int(86_400 - now % 86_400) + 1)
        self._count += 1
        return Decision(True)
