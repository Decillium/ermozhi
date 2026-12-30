"""Thread-safe bounded LRU sliding-window rate limiter keyed by pseudonymous participant_ref."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict

from fastapi import HTTPException, status

DEFAULT_MAX_KEYS = 10_000


class RateLimiter:
    """Bounded LRU in-memory sliding-window rate limiter.

    Uses an `OrderedDict` to bound memory usage at `max_keys` entries and evict the
    least-recently-used key when full, preventing unbounded growth under high traffic
    or spoofed-key floods.
    """

    def __init__(
        self,
        max_requests: int = 30,
        window_seconds: int = 60,
        max_keys: int = DEFAULT_MAX_KEYS,
    ) -> None:
        if max_requests <= 0:
            raise ValueError("max_requests must be strictly positive.")
        if window_seconds <= 0:
            raise ValueError("window_seconds must be strictly positive.")
        if max_keys <= 0:
            raise ValueError("max_keys must be strictly positive.")

        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self.max_keys = max_keys
        self._lock = threading.Lock()
        self._windows: OrderedDict[str, list[float]] = OrderedDict()

    def _prune_window(self, timestamps: list[float], window_start: float) -> list[float]:
        """Keep only timestamps strictly inside the active sliding window."""
        return [ts for ts in timestamps if ts > window_start]

    def _prune_expired_oldest(self, window_start: float) -> None:
        """Opportunistically drop oldest entries whose entire window has expired."""
        while self._windows:
            oldest_key, timestamps = next(iter(self._windows.items()))
            if timestamps and timestamps[-1] > window_start:
                break
            del self._windows[oldest_key]

    def is_allowed(self, key: str) -> tuple[bool, int, float]:
        """Check whether a request under `key` is permitted within the sliding window.

        Returns `(allowed, remaining_capacity, retry_after_seconds)`.
        """
        now = time.monotonic()
        window_start = now - self.window_seconds

        with self._lock:
            self._prune_expired_oldest(window_start)

            existing = self._windows.get(key)
            active = self._prune_window(existing, window_start) if existing is not None else []

            if key in self._windows:
                self._windows.move_to_end(key)
            elif len(self._windows) >= self.max_keys:
                # Evict least-recently-used key to guarantee bounded memory
                self._windows.popitem(last=False)

            if len(active) < self.max_requests:
                active.append(now)
                self._windows[key] = active
                remaining = self.max_requests - len(active)
                return True, remaining, 0.0

            self._windows[key] = active
            oldest_timestamp = active[0]
            retry_after = max(0.1, (oldest_timestamp + self.window_seconds) - now)
            return False, 0, round(retry_after, 2)

    def usage_ratio(self, key: str) -> float:
        """Return current active request utilization ratio `[0.0, 1.0+]` for Stage 1A gating."""
        now = time.monotonic()
        window_start = now - self.window_seconds
        with self._lock:
            existing = self._windows.get(key)
            if not existing:
                return 0.0
            active_count = sum(1 for ts in existing if ts > window_start)
            return active_count / self.max_requests

    def tracked_key_count(self) -> int:
        """Return number of keys currently tracked in the bounded LRU map."""
        with self._lock:
            return len(self._windows)

    def clear(self) -> None:
        """Clear all rate limit windows (primarily for testing)."""
        with self._lock:
            self._windows.clear()


# Default global rate limiter instance (30 req / 60s per participant_ref, max 10,000 keys)
default_rate_limiter = RateLimiter(max_requests=30, window_seconds=60, max_keys=DEFAULT_MAX_KEYS)


async def check_rate_limit(
    key: str,
    limiter: RateLimiter | None = None,
) -> None:
    """FastAPI helper enforcing rate limits; raises HTTP 429 when exceeded."""
    rl = limiter or default_rate_limiter
    allowed, _, retry_after = rl.is_allowed(key)
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded. Please retry later.",
            headers={"Retry-After": str(int(retry_after) + 1)},
        )
