"""The Actor's entry point (nix-apify overlay; replaces python-start's main.py, see UPSTREAM).

Only SDK wiring lives here: read the input, hand each start URL to the polite Fetcher (my_actor/polite.py:
address check, robots.txt, rate ceiling and redirects on every hop, bounded reads), push the record
my_actor/extract.py builds, and charge one `page-extracted` event per extracted page (a no-op while
actor.toml `[pricing] enabled = false`); stop when the run's charge limit is reached. The logic is the same
code tests/ run, so the image runs what is tested.
Apify SDK: https://docs.apify.com/sdk/python
"""

from __future__ import annotations

import asyncio

from apify import Actor

from .charge import charge
from .extract import FORMATS, extract, failed_record, page_record
from .polite import Fetcher, RateLimiter, make_client, normalise_url, resolve

SLEEP = asyncio.sleep  # the rate limiter's sleep (tests replace it)
TRANSPORT = None  # the HTTP transport (tests put an httpx.MockTransport here)
RESOLVER = resolve  # host -> addresses for the address check (tests replace it)
MAX_PAGES, MAX_RPM = 1000, 120  # the input schema's bounds, enforced here too


def _clamp(value: object, default: int, ceiling: int) -> int:
    try:
        number = int(value) if value is not None else default
    except (TypeError, ValueError):
        number = default
    return max(1, min(number, ceiling))


def start_urls(actor_input: dict) -> list[str]:
    """The start URLs, normalised (httpx's form) and RFC 3986-valid; anything else, and repeats, are
    skipped with a warning (no row: the contract's `url` must be a valid URI)."""
    urls: list[str] = []
    for source in actor_input.get("startUrls") or []:
        raw = source.get("url") if isinstance(source, dict) else source
        url = normalise_url(raw)
        if url is None:
            Actor.log.warning(f"Skipping start URL source {source!r}: only absolute http(s) URLs are supported")
        elif url in urls:
            Actor.log.warning(f"Skipping repeated start URL {url}")
        else:
            urls.append(url)
    return urls


async def main() -> None:
    async with Actor:
        actor_input = await Actor.get_input() or {}
        max_pages = _clamp(actor_input.get("maxPages"), 10, MAX_PAGES)
        formats = list(actor_input.get("formats") or FORMATS)
        limiter = RateLimiter(_clamp(actor_input.get("maxRequestsPerMinute"), 30, MAX_RPM), sleep=lambda s: SLEEP(s))

        async with make_client(TRANSPORT) as client:
            fetcher = Fetcher(
                client, limiter, respect_robots=actor_input.get("respectRobotsTxt", True) is not False,
                resolver=RESOLVER,
            )  # fmt: skip
            for url in start_urls(actor_input)[:max_pages]:
                Actor.log.info(f"Fetching {url}")
                try:
                    outcome = await fetcher.page(url)
                    if outcome.text is None:
                        await Actor.push_data(failed_record(url, outcome.status, outcome.error or "not extracted"))
                        continue
                    record = page_record(url, outcome.status, extract(outcome.text, outcome.final_url or url, formats))
                    await Actor.push_data(record)
                except Exception as e:  # one hostile page never ends the run
                    Actor.log.warning(f"{url}: {type(e).__name__}: {e}")
                    await Actor.push_data(failed_record(url, 0, f"failed: {type(e).__name__}: {e}"))
                    continue
                result = await charge("page-extracted")
                if result is not None and result.event_charge_limit_reached:
                    Actor.log.info("The run's charge limit is reached: stopping")
                    break
