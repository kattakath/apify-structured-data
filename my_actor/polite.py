"""Polite, bounded fetching, SDK-free (nix-apify overlay): start-URL normalisation, robots.txt, the
request-rate ceiling, the address check and the hand-followed redirects. httpx is the only network library;
the Apify SDK is never imported here, so tests/ drive this with httpx.MockTransport offline.

The scrape-harness safeguards restated for Apify's runtime, not imported:

- robots.txt (RFC 9309): fetched once per origin, following at most 5 redirects, reading at most 500 KiB.
  A 4xx file means no rules (allow all); a 5xx, a network error or a refused address means disallow all.
- Redirects are followed by hand, at most 5 hops. EVERY hop (the start URL included) must be http(s), must
  resolve only to public addresses (no loopback, private, link-local, reserved, multicast or unspecified),
  must be allowed by its own origin's robots.txt, and waits for the rate limiter before it is fetched.
- Each request is streamed inside a 60 s deadline; a page body stops at 5 MB; only HTML is read.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import urljoin
from urllib.robotparser import RobotFileParser

import httpx
from rfc3986_validator import validate_rfc3986

USER_AGENT = "structured-data-extractor/0.1 (+https://github.com/kattakath/apify-structured-data)"
ROBOTS_AGENT = "structured-data-extractor"  # the product token robots.txt groups match on
MAX_HOPS = 5
REQUEST_DEADLINE_S = 60.0
MAX_PAGE_BYTES = 5 * 1000 * 1000
MAX_ROBOTS_BYTES = 500 * 1024
HTML_TYPES = ("text/html", "application/xhtml+xml")
REDIRECTS = (301, 302, 303, 307, 308)
NOT_HTML = "not HTML"

Resolver = Callable[[str, int], Awaitable[list[str]]]


# ---- start URLs --------------------------------------------------------------------------------------


def normalise_url(raw: object) -> str | None:
    """`raw` as an absolute http(s) URI (httpx's normal form: IDNA host, percent-encoded path), or None."""
    if not isinstance(raw, str):
        return None
    try:
        url = httpx.URL(raw.strip())
    except (httpx.InvalidURL, ValueError, TypeError):
        return None
    out = str(url)
    if url.scheme not in ("http", "https") or not url.host or not validate_rfc3986(out, rule="URI"):
        return None
    return out


# ---- robots.txt and the rate ceiling -----------------------------------------------------------------


def robots_rules(status: int | None, text: str, agent: str = ROBOTS_AGENT) -> Callable[[str], bool]:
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
        self.interval = 60.0 / max(1, per_minute)
        self._clock, self._sleep = clock, sleep
        self._last: float | None = None

    async def wait(self) -> None:
        if self._last is not None:
            gap = self.interval - (self._clock() - self._last)
            if gap > 0:
                await self._sleep(gap)
        self._last = self._clock()


# ---- the address check -------------------------------------------------------------------------------


async def resolve(host: str, port: int) -> list[str]:
    """Every address `host` resolves to (the system resolver, off the event loop)."""
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


def public_address(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast  # is_global excludes shared (100.64/10), private, reserved, ...


class Refused(Exception):
    """A hop that must not be requested: its scheme or one of its addresses."""


async def check_target(url: str, resolver: Resolver) -> None:
    """Raise Refused unless `url` is http(s) and every address its host has is public."""
    parsed = httpx.URL(url)
    if parsed.scheme not in ("http", "https") or not parsed.host:
        raise Refused(f"refused: not an http(s) URL ({parsed.scheme or 'no'} scheme)")
    try:
        addresses = [str(ipaddress.ip_address(parsed.host))]
    except ValueError:
        try:
            addresses = await resolver(parsed.host, parsed.port or (443 if parsed.scheme == "https" else 80))
        except OSError as e:
            raise Refused(f"fetch failed: cannot resolve {parsed.host} ({e})") from None
    bad = [a for a in addresses if not public_address(a)]
    if bad or not addresses:
        raise Refused(f"refused: {parsed.host} resolves to a non-public address ({', '.join(bad) or 'none'})")


# ---- fetching ----------------------------------------------------------------------------------------


def make_client(transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    """The one HTTP client: our UA, NO automatic redirects (each hop is checked by hand), 30 s per phase."""
    return httpx.AsyncClient(
        headers={"User-Agent": USER_AGENT}, follow_redirects=False, timeout=httpx.Timeout(30.0), transport=transport
    )


@dataclass
class Response:
    status: int
    location: str | None
    content_type: str
    body: bytes
    truncated: bool
    charset: str | None


@dataclass
class Outcome:
    """A page's fetch: `text` and `final_url` when it may be extracted, else `status` (0: no response)
    and `error`."""

    status: int
    text: str | None = None
    final_url: str | None = None
    error: str | None = None


def _html(content_type: str) -> bool:
    return not content_type or content_type.split(";", 1)[0].strip().lower() in HTML_TYPES


class Fetcher:
    def __init__(
        self,
        client: httpx.AsyncClient,
        limiter: RateLimiter,
        *,
        respect_robots: bool = True,
        resolver: Resolver = resolve,
    ) -> None:
        self.client, self.limiter, self.respect_robots, self.resolver = client, limiter, respect_robots, resolver
        self._robots: dict[str, Callable[[str], bool]] = {}

    async def _request(self, url: str, limit: int, *, html_only: bool) -> Response:
        """One GET, streamed inside the deadline; the body is read only for a final, wanted response."""
        async with asyncio.timeout(REQUEST_DEADLINE_S), self.client.stream("GET", url) as r:
            ctype = r.headers.get("content-type", "")
            body, truncated = bytearray(), False
            wanted = r.status_code not in REDIRECTS and r.status_code < 400 and (not html_only or _html(ctype))
            if wanted or (not html_only and 200 <= r.status_code < 300):
                async for chunk in r.aiter_bytes():
                    body += chunk
                    if len(body) > limit:
                        truncated = True
                        break
            return Response(r.status_code, r.headers.get("location"), ctype, bytes(body[:limit]), truncated,
                            r.charset_encoding)  # fmt: skip

    async def _robots_for(self, url: str) -> Callable[[str], bool]:
        parsed = httpx.URL(url)
        origin = f"{parsed.scheme}://{parsed.netloc.decode('ascii')}/robots.txt"
        key = origin
        if key in self._robots:
            return self._robots[key]
        target, rules = origin, robots_rules(None, "")
        try:
            for _ in range(MAX_HOPS + 1):
                await check_target(target, self.resolver)
                await self.limiter.wait()
                r = await self._request(target, MAX_ROBOTS_BYTES, html_only=False)
                if r.status in REDIRECTS and r.location:
                    target = urljoin(target, r.location)
                    continue
                rules = robots_rules(r.status, r.body.decode(r.charset or "utf-8", errors="replace"))
                break
        except (Refused, httpx.HTTPError, httpx.InvalidURL, TimeoutError, LookupError):
            rules = robots_rules(None, "")  # unreachable: disallow all
        self._robots[key] = rules
        return rules

    async def page(self, url: str) -> Outcome:
        """Fetch `url`, following at most MAX_HOPS redirects, each hop checked (see the module doc)."""
        target = url
        try:
            for hop in range(MAX_HOPS + 1):
                await check_target(target, self.resolver)
                if self.respect_robots and not (await self._robots_for(target))(target):
                    return Outcome(0, error="blocked by robots.txt")
                await self.limiter.wait()
                r = await self._request(target, MAX_PAGE_BYTES, html_only=True)
                if r.status in REDIRECTS and r.location:
                    if hop == MAX_HOPS:
                        return Outcome(r.status, error=f"too many redirects (more than {MAX_HOPS})")
                    target = urljoin(target, r.location)
                    continue
                if r.status in REDIRECTS:
                    return Outcome(r.status, error="redirect without Location")
                if r.status >= 400:
                    return Outcome(r.status, error=f"HTTP {r.status}")
                if not _html(r.content_type):
                    return Outcome(r.status, error=f"{NOT_HTML}: {r.content_type}")
                if r.truncated:
                    return Outcome(r.status, error=f"page larger than {MAX_PAGE_BYTES} bytes (not extracted)")
                try:
                    text = r.body.decode(r.charset or "utf-8", errors="replace")
                except LookupError:  # an unknown charset name
                    text = r.body.decode("utf-8", errors="replace")
                return Outcome(r.status, text=text, final_url=target)
        except Refused as e:
            return Outcome(0, error=str(e))
        except TimeoutError:
            return Outcome(0, error=f"fetch failed: no complete response within {REQUEST_DEADLINE_S:.0f} s")
        except (httpx.HTTPError, httpx.InvalidURL) as e:
            return Outcome(0, error=f"fetch failed: {type(e).__name__}: {e}")
        raise AssertionError("unreachable")  # pragma: no cover
