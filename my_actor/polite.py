"""Polite, bounded fetching, SDK-free (nix-apify overlay): start-URL normalisation, robots.txt, the
request-rate ceiling, the address check and the hand-followed redirects. httpx is the only network library;
the Apify SDK is never imported here, so tests/ drive this with httpx.MockTransport offline.

The scrape-harness safeguards restated for Apify's runtime, not imported. Importing them is impossible: the
image installs only requirements.txt with pip, and scrape-harness is a Nix-built package that is not on PyPI.
A parity test has nothing to compare either, because scrape-harness holds no such constants: crawlee applies
its robots.txt and rate limits (crawl.py). The limits below are this module's own, and tests/ hold the README
to them.

- robots.txt (RFC 9309): fetched once per origin, following at most 5 redirects, reading at most 500 KiB.
  A 4xx file means no rules (allow all); a 5xx, a network error or a refused address means disallow all.
- Redirects are followed by hand, at most 5 hops. EVERY hop (the start URL included) must be http(s), must
  resolve only to public addresses (no loopback, private, link-local, reserved, multicast or unspecified),
  must be allowed by its own origin's robots.txt, and waits for the rate limiter before it is fetched.
  The request connects to the address that was checked (pinned_request), never to a second lookup of the
  name, so a DNS answer that changes between the check and the connect (rebinding) cannot reach a private
  address. Ported from nix-apify templates/actor/my_actor/fetch.py (d0a20ea), which owns the pattern.
- Each request is streamed inside a 60 s deadline; a page body stops at 5 MB; only HTML is read.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import pathlib
import socket
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import urljoin
from urllib.robotparser import RobotFileParser

import httpx
from rfc3986_validator import validate_rfc3986


def _actor_spec() -> dict:
    """The Actor's name and version, from .actor/actor.json (their one source; the image copies the whole
    repository, so the file sits beside my_actor/ there as here)."""
    return json.loads((pathlib.Path(__file__).resolve().parent.parent / ".actor" / "actor.json").read_text())


_SPEC = _actor_spec()
ROBOTS_AGENT = _SPEC["name"]  # the product token robots.txt groups match on
USER_AGENT = f"{ROBOTS_AGENT}/{_SPEC['version']} (+https://github.com/kattakath/apify-structured-data)"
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


async def check_target(url: str, resolver: Resolver) -> str:
    """Raise Refused unless `url` is http(s) and every address its host has is public; return the address
    to connect to (the first one checked), so the request cannot re-resolve to another (DNS rebinding)."""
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
    return addresses[0].split("%", 1)[0]


def pinned_request(client: httpx.AsyncClient, url: str, address: str) -> httpx.Request:
    """A GET of `url` sent to the checked `address`: the URL's host becomes the address, while the Host
    header and the TLS server name (SNI, and the certificate's hostname check: httpcore passes
    `sni_hostname` to the TLS handshake as `server_hostname`) stay the URL's own host.

    The client now sees only the address, so two things keyed by host are switched off:
    - `Connection: close`: httpcore's pool reuses a connection by origin alone (scheme, host, port), so a
      kept-alive connection verified for one name would serve another name on the same address;
    - cookies: the jar would file them under the address (shared by every site on it), so it is emptied
      before each request and none is sent. A site that needs a cookie across redirects is not supported."""
    parsed = httpx.URL(url)
    extensions = {}
    try:
        ipaddress.ip_address(parsed.host)
    except ValueError:
        extensions["sni_hostname"] = parsed.host
    client.cookies.clear()
    return client.build_request(
        "GET",
        parsed.copy_with(host=address),
        headers={"Host": parsed.netloc.decode("ascii"), "Connection": "close"},
        extensions=extensions,
    )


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

    async def _request(self, url: str, address: str, limit: int, *, html_only: bool) -> Response:
        """One GET to the checked `address`, streamed inside the deadline; the body is read only for a final,
        wanted response."""
        async with asyncio.timeout(REQUEST_DEADLINE_S):
            r = await self.client.send(pinned_request(self.client, url, address), stream=True)
            try:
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
            finally:
                await r.aclose()

    async def _robots_for(self, url: str) -> Callable[[str], bool]:
        parsed = httpx.URL(url)
        origin = f"{parsed.scheme}://{parsed.netloc.decode('ascii')}/robots.txt"
        key = origin
        if key in self._robots:
            return self._robots[key]
        target, rules = origin, robots_rules(None, "")
        try:
            for _ in range(MAX_HOPS + 1):
                address = await check_target(target, self.resolver)
                await self.limiter.wait()
                r = await self._request(target, address, MAX_ROBOTS_BYTES, html_only=False)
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
                address = await check_target(target, self.resolver)
                if self.respect_robots and not (await self._robots_for(target))(target):
                    return Outcome(0, error="blocked by robots.txt")
                await self.limiter.wait()
                r = await self._request(target, address, MAX_PAGE_BYTES, html_only=True)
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
