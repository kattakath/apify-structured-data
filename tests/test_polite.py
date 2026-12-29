"""Polite, bounded fetching, offline: real httpx over httpx.MockTransport, a stand-in resolver, a fake clock
and a recording sleep (no network, no waiting)."""

import asyncio
import json
import pathlib
import re

import httpx
import pytest
from fixtures import HTML, JSONLD_ONLY, meant, public_resolver, redirect, respond, site

from my_actor import polite
from my_actor.polite import (
    MAX_HOPS,
    MAX_PAGE_BYTES,
    MAX_ROBOTS_BYTES,
    USER_AGENT,
    Fetcher,
    RateLimiter,
    Refused,
    check_target,
    make_client,
    normalise_url,
    public_address,
    robots_rules,
)

A = "https://a.invalid"
B = "https://b.invalid"
ALLOW_ALL = respond(200, "User-agent: *\nDisallow:\n", {"content-type": "text/plain"})
NO_PRIVATE = respond(200, "User-agent: *\nDisallow: /private/\n", {"content-type": "text/plain"})


# ---- robots rules, rate ceiling, URLs, addresses -----------------------------------------------------


def test_robots_rules_from_a_fetched_file():
    rules = robots_rules(200, "User-agent: *\nDisallow: /private/\n")
    assert rules(f"{A}/widgets/blue")
    assert not rules(f"{A}/private/blue")


def test_missing_robots_txt_allows_everything():
    assert robots_rules(404, "")(f"{A}/private/blue")


def test_unreachable_robots_txt_disallows_everything():
    assert not robots_rules(503, "")(f"{A}/widgets/blue")
    assert not robots_rules(None, "")(f"{A}/widgets/blue")  # network error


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


def test_rate_limiter_clamps_to_at_least_one_per_minute():
    assert RateLimiter(0).interval == 60.0
    assert RateLimiter(-5).interval == 60.0


def test_normalise_url():
    assert normalise_url("https://example.invalid/widgets/blue") == "https://example.invalid/widgets/blue"
    assert normalise_url("https://例え.テスト/パス?q=ü") == "https://xn--r8jz45g.xn--zckzah/%E3%83%91%E3%82%B9?q=%C3%BC"
    assert normalise_url(" https://example.invalid/a b ") == "https://example.invalid/a%20b"
    for bad in ["ftp://example.invalid/", "file:///etc/passwd", "/relative", "https://", "", None, 42, "http://[::1"]:
        assert normalise_url(bad) is None, bad


@pytest.mark.parametrize(
    "address", ["127.0.0.1", "10.0.0.7", "192.168.1.1", "169.254.169.254", "::1", "fe80::1%en0", "0.0.0.0",
                "240.0.0.1", "224.0.0.1", "::ffff:127.0.0.1", "fc00::1", "100.64.0.1"],
)  # fmt: skip
def test_non_public_addresses_are_refused(address):
    assert not public_address(address)


def test_public_addresses_pass():
    assert public_address("1.1.1.1") and public_address("2606:4700:4700::1111")


def test_check_target():
    run = asyncio.run
    run(check_target(f"{A}/x", public_resolver))
    for url, why in [
        ("http://169.254.169.254/latest/meta-data/", "non-public"),
        ("http://localhost:8080/", "non-public"),
        ("https://intranet.invalid/", "non-public"),
        ("file:///etc/passwd", r"not an http\(s\) URL"),
    ]:
        with pytest.raises(Refused, match=why):
            run(check_target(url, public_resolver))

    async def unresolvable(host, port):
        raise OSError("no such host")

    with pytest.raises(Refused, match="cannot resolve"):
        run(check_target(f"{A}/x", unresolvable))


def test_the_client_never_follows_redirects_itself():
    client = make_client(site({}))  # a mock transport: the default one loads CA certs, absent in the Nix sandbox
    assert client.follow_redirects is False
    assert client.headers["user-agent"] == USER_AGENT
    assert client.timeout == httpx.Timeout(30.0)
    asyncio.run(client.aclose())


def test_the_user_agent_names_the_actor_and_version_from_actor_json():
    spec = json.loads((pathlib.Path(__file__).parent.parent / ".actor" / "actor.json").read_text())
    assert USER_AGENT.startswith(f"{spec['name']}/{spec['version']} ")
    assert polite.ROBOTS_AGENT == spec["name"]


def test_the_readme_states_the_limits_the_code_enforces():
    """README.md is the Store-facing contract and cannot interpolate, so each stated limit is held to its
    constant here."""
    readme = (pathlib.Path(__file__).parent.parent / "README.md").read_text()
    stated = {
        "redirects": re.findall(r"followed by the Actor itself, at most (\d+)\.", readme),
        "more than": re.findall(r"More than (\d+) redirects", readme),
        "robots hops": re.findall(r"following at most (\d+) redirects", readme),
        "robots KiB": re.findall(r"reading at most (\d+) KiB", readme),
        "deadline": re.findall(r"complete within (\d+) seconds", readme),
        "page MB": re.findall(r"\n?\s*(\d+) MB is not extracted", readme),
    }
    assert stated == {
        "redirects": [str(MAX_HOPS)],
        "more than": [str(MAX_HOPS)],
        "robots hops": [str(MAX_HOPS)],
        "robots KiB": [str(MAX_ROBOTS_BYTES // 1024)],
        "deadline": [f"{polite.REQUEST_DEADLINE_S:g}"],
        "page MB": [str(MAX_PAGE_BYTES // 1000 // 1000)],
    }
    assert MAX_ROBOTS_BYTES % 1024 == 0 and MAX_PAGE_BYTES % (1000 * 1000) == 0  # whole units, as stated


# ---- the Fetcher over a mock transport ---------------------------------------------------------------


def _fetch(routes, url, *, respect_robots=True, resolver=public_resolver):
    """Fetch one page; returns (outcome, requested URLs, limiter sleeps, the requests' user agents)."""
    sent, slept = [], []

    async def sleep(seconds):
        slept.append(seconds)

    async def go():
        async with make_client(site(routes, sent)) as client:
            limiter = RateLimiter(60, clock=lambda: 0.0, sleep=sleep)  # frozen clock: every wait sleeps 1 s
            return await Fetcher(client, limiter, respect_robots=respect_robots, resolver=resolver).page(url)

    outcome = asyncio.run(go())
    return outcome, [meant(r) for r in sent], slept, {r.headers["user-agent"] for r in sent}


def test_a_page_is_fetched_after_its_robots_txt_and_each_request_waits_for_the_limiter():
    outcome, sent, slept, agents = _fetch({f"{A}/robots.txt": ALLOW_ALL, f"{A}/p": respond(200, JSONLD_ONLY)}, f"{A}/p")
    assert outcome.status == 200 and outcome.text == JSONLD_ONLY and outcome.final_url == f"{A}/p"
    assert sent == [f"{A}/robots.txt", f"{A}/p"]
    assert slept == [1.0]  # the second request waited out the 60/min gap
    assert agents == {USER_AGENT}


def test_a_redirect_to_a_path_robots_disallows_is_blocked_and_never_fetched():
    routes = {
        f"{A}/robots.txt": ALLOW_ALL,
        f"{A}/go": redirect(f"{B}/private/secret"),
        f"{B}/robots.txt": NO_PRIVATE,
        f"{B}/private/secret": respond(200, JSONLD_ONLY),
    }
    outcome, sent, slept, _ = _fetch(routes, f"{A}/go")
    assert outcome.text is None and outcome.status == 0 and outcome.error == "blocked by robots.txt"
    assert sent == [f"{A}/robots.txt", f"{A}/go", f"{B}/robots.txt"]
    assert len(slept) == len(sent) - 1  # every request after the first waited


def test_a_redirect_to_the_metadata_address_is_refused_and_never_fetched():
    routes = {f"{A}/robots.txt": ALLOW_ALL, f"{A}/go": redirect("http://169.254.169.254/latest/meta-data/")}
    outcome, sent, _, _ = _fetch(routes, f"{A}/go")
    assert outcome.text is None and outcome.status == 0 and "non-public address (169.254.169.254)" in outcome.error
    assert sent == [f"{A}/robots.txt", f"{A}/go"]


def test_a_redirect_to_another_scheme_is_refused():
    routes = {f"{A}/robots.txt": ALLOW_ALL, f"{A}/go": redirect("file:///etc/passwd")}
    outcome, sent, _, _ = _fetch(routes, f"{A}/go")
    assert outcome.text is None and "not an http(s) URL" in outcome.error
    assert sent == [f"{A}/robots.txt", f"{A}/go"]


def test_a_start_url_on_a_private_address_is_refused_before_any_request():
    outcome, sent, _, _ = _fetch({}, "http://localhost:8080/admin")
    assert "non-public address (127.0.0.1)" in outcome.error and sent == []


def test_a_followed_redirect_is_extracted_from_the_final_url():
    routes = {f"{A}/robots.txt": ALLOW_ALL, f"{A}/old": redirect("/new", 301), f"{A}/new": respond(200, JSONLD_ONLY)}
    outcome, sent, _, _ = _fetch(routes, f"{A}/old")
    assert outcome.text == JSONLD_ONLY and outcome.final_url == f"{A}/new"
    assert sent == [f"{A}/robots.txt", f"{A}/old", f"{A}/new"]  # robots.txt fetched once for the origin


def test_more_than_five_redirects_give_an_error():
    routes = {f"{A}/robots.txt": ALLOW_ALL} | {f"{A}/r{i}": redirect(f"/r{i + 1}") for i in range(10)}
    outcome, sent, _, _ = _fetch(routes, f"{A}/r0")
    assert outcome.text is None and "too many redirects" in outcome.error
    assert sent.count(f"{A}/robots.txt") == 1 and len(sent) == 1 + MAX_HOPS + 1


def test_a_redirect_without_location_gives_an_error():
    routes = {f"{A}/robots.txt": ALLOW_ALL, f"{A}/bare": respond(302, "<html>moved</html>")}
    outcome, _, _, _ = _fetch(routes, f"{A}/bare")
    assert outcome.text is None and outcome.status == 302 and outcome.error == "redirect without Location"


def test_non_html_is_not_read_and_gives_an_error():
    routes = {f"{A}/robots.txt": ALLOW_ALL, f"{A}/f.pdf": respond(200, "%PDF", {"content-type": "application/pdf"})}
    outcome, _, _, _ = _fetch(routes, f"{A}/f.pdf")
    assert outcome.text is None and outcome.status == 200 and outcome.error == "not HTML: application/pdf"


def test_a_page_over_5_mb_is_not_extracted():
    big = b"<html>" + b"x" * (MAX_PAGE_BYTES + 10)
    routes = {f"{A}/robots.txt": ALLOW_ALL, f"{A}/big": respond(200, content=big)}
    outcome, _, _, _ = _fetch(routes, f"{A}/big")
    assert outcome.text is None and "larger than" in outcome.error


def test_robots_txt_is_read_up_to_500_kib():
    padding = "# " + "x" * (MAX_ROBOTS_BYTES + 100) + "\n"
    late_rule = respond(200, "User-agent: *\n" + padding + "Disallow: /\n", {"content-type": "text/plain"})
    routes = {f"{A}/robots.txt": late_rule, f"{A}/p": respond(200, JSONLD_ONLY)}
    outcome, _, _, _ = _fetch(routes, f"{A}/p")
    assert outcome.text == JSONLD_ONLY  # the Disallow after 500 KiB was never read


def test_robots_txt_redirects_are_followed():
    routes = {
        f"{A}/robots.txt": redirect(f"{B}/robots.txt", 301),
        f"{B}/robots.txt": NO_PRIVATE,
        f"{A}/private/x": respond(200, JSONLD_ONLY),
    }
    outcome, sent, _, _ = _fetch(routes, f"{A}/private/x")
    assert outcome.error == "blocked by robots.txt" and f"{A}/private/x" not in sent


def test_robots_off_skips_robots_txt_but_not_the_address_check():
    routes = {f"{A}/go": redirect("http://169.254.169.254/"), f"{A}/p": respond(200, JSONLD_ONLY)}
    outcome, sent, _, _ = _fetch(routes, f"{A}/p", respect_robots=False)
    assert outcome.text == JSONLD_ONLY and sent == [f"{A}/p"]
    outcome, _, _, _ = _fetch(routes, f"{A}/go", respect_robots=False)
    assert "non-public" in outcome.error


def test_a_slow_response_hits_the_deadline(monkeypatch):
    monkeypatch.setattr(polite, "REQUEST_DEADLINE_S", 0.05)

    async def slow(request):
        await asyncio.sleep(1)
        return httpx.Response(200, text=JSONLD_ONLY, headers=HTML)

    async def go():
        async with make_client(httpx.MockTransport(slow)) as client:
            limiter = RateLimiter(120)
            return await Fetcher(client, limiter, respect_robots=False, resolver=public_resolver).page(f"{A}/p")

    outcome = asyncio.run(go())
    assert outcome.text is None and outcome.status == 0 and "no complete response" in outcome.error


def test_a_network_error_gives_an_error():
    def boom(request):
        raise httpx.ConnectError("connection refused")

    async def go():
        async with make_client(httpx.MockTransport(boom)) as client:
            return await Fetcher(client, RateLimiter(120), resolver=public_resolver).page(f"{A}/p")

    outcome = asyncio.run(go())  # robots.txt unreachable too: disallow all, so the page is blocked
    assert outcome.error == "blocked by robots.txt"


# ---- DNS rebinding: the request goes to the checked address ------------------------------------------


def _pinned(handler, url, resolver, *, respect_robots=False):
    async def go():
        async with make_client(httpx.MockTransport(handler)) as client:
            return await Fetcher(client, RateLimiter(120), respect_robots=respect_robots, resolver=resolver).page(url)

    return asyncio.run(go())


def test_the_request_connects_to_the_checked_address_not_a_second_lookup():
    sent = []
    answers = iter([["1.1.1.1"], ["127.0.0.1"]])  # a rebinding resolver: public at the check, loopback after

    async def rebinding(host, port):
        return next(answers)

    def handler(request):
        sent.append((request.url.host, request.headers["host"], request.extensions.get("sni_hostname")))
        return httpx.Response(200, headers=HTML, content=b"<p>ok</p>")

    outcome = _pinned(handler, "https://a.invalid:8443/start", rebinding)
    assert outcome.text == "<p>ok</p>" and outcome.final_url == "https://a.invalid:8443/start"
    assert sent == [("1.1.1.1", "a.invalid:8443", "a.invalid")]  # the resolver was asked once, never again


def test_a_rebinding_redirect_target_is_refused_at_its_own_check():
    sent = []
    answers = {"a.invalid": iter([["1.1.1.1"]]), "b.invalid": iter([["10.0.0.7"]])}

    async def rebinding(host, port):
        return next(answers[host])

    def handler(request):
        sent.append(request.url.host)
        return httpx.Response(302, headers={"location": "https://b.invalid/in"})

    outcome = _pinned(handler, f"{A}/start", rebinding)
    assert outcome.error.startswith("refused") and sent == ["1.1.1.1"]


def test_a_pinned_request_never_reuses_a_connection_or_carries_a_cookie():
    sent = []

    def handler(request):
        sent.append((request.headers.get("connection"), request.headers.get("cookie")))
        if request.url.path == "/start":
            return httpx.Response(302, headers={"location": "https://b.invalid/end", "set-cookie": "s=1; Path=/"})
        return httpx.Response(200, headers=HTML, content=b"<p>end</p>")

    outcome = _pinned(handler, f"{A}/start", public_resolver)  # both names resolve to the same address
    assert outcome.text == "<p>end</p>"
    assert sent == [("close", None), ("close", None)]


def test_an_ip_literal_url_is_sent_without_a_server_name():
    sent = []

    def handler(request):
        sent.append((request.url.host, request.headers["host"], "sni_hostname" in request.extensions))
        return httpx.Response(200, headers=HTML, content=b"<p>ip</p>")

    outcome = _pinned(handler, "https://1.1.1.1/p", public_resolver)
    assert outcome.text == "<p>ip</p>" and sent == [("1.1.1.1", "1.1.1.1", False)]
