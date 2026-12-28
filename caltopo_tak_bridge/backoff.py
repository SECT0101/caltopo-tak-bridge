"""Shared back-off rule: 5 s, 15 s, 1 min, then 5 min; give up after N failures in a row."""
from __future__ import annotations

import asyncio
import logging


class GiveUp(RuntimeError):
    """Raised when a connection has failed too many times in a row."""


class Backoff:
    def __init__(self, name: str, steps: list[float], max_failures: int):
        self.name = name
        self.steps = steps
        self.max_failures = max_failures
        self.failures = 0
        self.log = logging.getLogger(f"backoff.{name}")

    def ok(self) -> None:
        if self.failures:
            self.log.info("%s recovered after %d failure(s)", self.name, self.failures)
        self.failures = 0

    async def fail(self, err: BaseException | str) -> None:
        self.failures += 1
        if self.failures >= self.max_failures:
            raise GiveUp(f"{self.name}: {self.failures} failures in a row, last: {err}")
        delay = self.steps[min(self.failures - 1, len(self.steps) - 1)]
        self.log.warning("%s failed (%d/%d): %s; retrying in %ss", self.name, self.failures, self.max_failures, err, delay)
        await asyncio.sleep(delay)
