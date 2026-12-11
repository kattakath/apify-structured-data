"""The Actor's entry point (nix-apify overlay; replaces python-start's main.py, see UPSTREAM).

Only SDK and network wiring lives here: read the input, honour robots.txt and the rate ceiling, fetch each
start URL with httpx, push the record `extract()` builds, and charge one `page-extracted` event per page that
was fetched and extracted (a no-op while actor.toml `[pricing] enabled = false`). The logic is
my_actor/extract.py and my_actor/polite.py, the same code tests/ run, so the image runs what is tested.
Apify SDK: https://docs.apify.com/sdk/python
"""

from __future__ import annotations

import asyncio
from urllib.parse import urlsplit

from apify import Actor
from httpx import AsyncClient, HTTPError, InvalidURL

FETCH_ERRORS = (HTTPError, InvalidURL)  # InvalidURL is not an HTTPError

from .charge import charge
from .extract import FORMATS, extract, failed_record, page_record
from .polite import USER_AGENT, RateLimiter, robots_rules

SLEEP = asyncio.sleep  # the rate limiter's sleep (tests replace it)
MAX_PAGES, MAX_RPM = 1000, 120  # the input schema's maxima, enforced here too


def _start_urls(actor_input: dict) -> list[str]:
    urls: list[str] = []
    for source in actor_input.get("startUrls") or []:
        url = source.get("url") if isinstance(source, dict) else source
        if url in urls:
            continue
        if (
            isinstance(url, str)
            and url.startswith(("http://", "https://"))
            and urlsplit(url).netloc
            and not any(c.isspace() for c in url)
        ):
            urls.append(url)
        else:  # no record: the contract's `url` must be a valid URI
            Actor.log.warning(f"Skipping start URL source {source!r}: only absolute http(s) URLs are supported")
    return urls


async def main() -> None:
    async with Actor:
        actor_input = await Actor.get_input() or {}
        max_pages = min(int(actor_input.get("maxPages", 10)), MAX_PAGES)
        formats = list(actor_input.get("formats") or FORMATS)
        respect_robots = actor_input.get("respectRobotsTxt", True) is not False
        limiter = RateLimiter(
            min(int(actor_input.get("maxRequestsPerMinute", 30)), MAX_RPM), sleep=lambda s: SLEEP(s)
        )
        robots: dict[str, object] = {}  # origin -> url -> allowed?

        async with AsyncClient(headers={"User-Agent": USER_AGENT}, follow_redirects=True, timeout=30) as client:

            async def allowed(url: str) -> bool:
                parts = urlsplit(url)
                origin = f"{parts.scheme}://{parts.netloc}"
                if origin not in robots:
                    await limiter.wait()
                    try:
                        response = await client.get(f"{origin}/robots.txt")
                        robots[origin] = robots_rules(response.status_code, response.text)
                    except FETCH_ERRORS:
                        robots[origin] = robots_rules(None, "")
                return robots[origin](url)

            for url in _start_urls(actor_input)[:max_pages]:
                if respect_robots and not await allowed(url):
                    await Actor.push_data(failed_record(url, 0, "blocked by robots.txt"))
                    continue
                await limiter.wait()
                Actor.log.info(f"Fetching {url}")
                try:
                    response = await client.get(url)
                except InvalidURL as e:  # no record: the contract's `url` must be a valid URI
                    Actor.log.warning(f"Skipping start URL {url!r}: {e}")
                    continue
                except HTTPError as e:
                    await Actor.push_data(failed_record(url, 0, f"fetch failed: {type(e).__name__}: {e}"))
                    continue
                if response.status_code >= 400:
                    await Actor.push_data(failed_record(url, response.status_code, f"HTTP {response.status_code}"))
                    continue
                await Actor.push_data(page_record(url, response.status_code, extract(response.text, str(response.url), formats)))
                await charge("page-extracted")
