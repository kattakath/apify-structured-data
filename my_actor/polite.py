"""Politeness, SDK-free (nix-apify overlay): robots.txt rules and a request-rate ceiling.

The scrape-harness safeguards restated for Apify's runtime, not imported. robots.txt follows RFC 9309
section 2.3.1: a 4xx file means no rules (allow all); a 5xx or a network error means disallow all.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from urllib.robotparser import RobotFileParser

USER_AGENT = "structured-data-extractor"


def robots_rules(status: int | None, text: str, agent: str = USER_AGENT) -> Callable[[str], bool]:
    """`url -> allowed?` from a robots.txt response (`status` None: the fetch itself failed)."""
    if status is not None and 400 <= status < 500:
        return lambda url: True
    if status is None or not 200 <= status < 300:
        return lambda url: False
    parser = RobotFileParser()
    parser.parse(text.splitlines())
    return lambda url: parser.can_fetch(agent, url)


class RateLimiter:
    """At most `per_minute` requests a minute: `await wait()` before each one sleeps out the gap."""

    def __init__(
        self,
        per_minute: int,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.interval = 60.0 / per_minute
        self._clock, self._sleep = clock, sleep
        self._last: float | None = None

    async def wait(self) -> None:
        if self._last is not None:
            gap = self.interval - (self._clock() - self._last)
            if gap > 0:
                await self._sleep(gap)
        self._last = self._clock()
