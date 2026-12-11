"""The politeness helpers, offline: robots.txt rules and the request-rate ceiling (no real clock or sleep)."""

import asyncio

from my_actor.polite import RateLimiter, robots_rules

ROBOTS = "User-agent: *\nDisallow: /private/\n"


def test_robots_rules_from_a_fetched_file():
    rules = robots_rules(200, ROBOTS)
    assert rules("https://example.invalid/widgets/blue")
    assert not rules("https://example.invalid/private/blue")


def test_missing_robots_txt_allows_everything():
    rules = robots_rules(404, "")
    assert rules("https://example.invalid/private/blue")


def test_unreachable_robots_txt_disallows_everything():
    assert not robots_rules(503, "")("https://example.invalid/widgets/blue")
    assert not robots_rules(None, "")("https://example.invalid/widgets/blue")  # network error


def test_rate_limiter_spaces_requests():
    now = [100.0]
    slept = []

    async def sleep(seconds):
        slept.append(seconds)
        now[0] += seconds

    limiter = RateLimiter(30, clock=lambda: now[0], sleep=sleep)  # one request per 2 s

    async def three():
        for _ in range(3):
            await limiter.wait()
            now[0] += 0.5  # the request itself takes 0.5 s

    asyncio.run(three())
    assert slept == [1.5, 1.5]
