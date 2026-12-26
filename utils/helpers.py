from __future__ import annotations

import asyncio
import time


class RateLimiter:
    """At most one request per min_interval seconds."""

    def __init__(self, min_interval: float) -> None:
        self.min_interval = min_interval
        self._lock = asyncio.Lock()
        self._last = 0.0

    async def wait(self) -> None:
        async with self._lock:
            delay = self._last + self.min_interval - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            self._last = time.monotonic()


def pct(a: float, b: float) -> float:
    """By how many percent a is above b."""
    return (a / b - 1.0) * 100.0 if b else 0.0
