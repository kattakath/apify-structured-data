"""The entry point, offline: main() hands each start URL to the polite Fetcher (real httpx over an
httpx.MockTransport, a stand-in resolver), pushes one contract-valid record per page and charges one
`page-extracted` per extracted page. Only the Apify SDK is a stand-in (it exists only in the image)."""

import asyncio
import importlib
import json
import sys
import types
from pathlib import Path

import pytest
from fixtures import BASE, DEEP_JSONLD, JSONLD_ONLY, MALFORMED_JSONLD, meant, public_resolver, redirect, respond, site
from jsonschema import Draft202012Validator, FormatChecker

from my_actor.extract import extract

CONTRACT = json.loads(
    (Path(__file__).parent.parent / "records" / "structured_page.v1.json").read_text(encoding="utf-8")
)
VALIDATOR = Draft202012Validator(CONTRACT, format_checker=FormatChecker())
ROBOTS = "https://example.invalid/robots.txt"

ROUTES = {
    ROBOTS: respond(200, "User-agent: *\nDisallow: /private/\n", {"content-type": "text/plain"}),
    BASE: respond(200, JSONLD_ONLY),
    "https://example.invalid/widgets/broken": respond(200, MALFORMED_JSONLD),
    "https://example.invalid/widgets/deep": respond(200, DEEP_JSONLD),
    "https://example.invalid/private/red": respond(200, JSONLD_ONLY),
    "https://example.invalid/widgets/moved": redirect("http://169.254.169.254/latest/meta-data/"),
    "https://example.invalid/widgets/%C3%BCber": respond(200, JSONLD_ONLY),
    "https://example.invalid/widgets/bare": respond(302, "<html>moved</html>"),
}


class FakeActor:
    pushed: list = []
    warnings: list = []
    actor_input: dict = {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    @staticmethod
    async def get_input():
        return FakeActor.actor_input

    @staticmethod
    async def push_data(data):
        FakeActor.pushed.append(data)

    log = types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda m, *a, **k: FakeActor.warnings.append(m))


def _run(monkeypatch, actor_input, *, charge_results=None, extract_with=None):
    """Run main(); returns (pushed rows, charges, requested URLs, limiter sleeps)."""
    monkeypatch.setitem(sys.modules, "apify", types.SimpleNamespace(Actor=FakeActor()))
    monkeypatch.delitem(sys.modules, "my_actor.main", raising=False)
    main = importlib.import_module("my_actor.main")
    charged, sent, slept = [], [], []
    results = iter(charge_results or [])

    async def charge(event, count=1):
        charged.append((event, count))
        return next(results, None)

    async def sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(main, "charge", charge)
    monkeypatch.setattr(main, "SLEEP", sleep)
    monkeypatch.setattr(main, "TRANSPORT", site(ROUTES, sent))
    monkeypatch.setattr(main, "RESOLVER", public_resolver)
    if extract_with is not None:
        monkeypatch.setattr(main, "extract", extract_with)
    FakeActor.pushed, FakeActor.warnings, FakeActor.actor_input = [], [], actor_input
    asyncio.run(main.main())
    for record in FakeActor.pushed:
        VALIDATOR.validate(record)  # every pushed row, in every test
    return FakeActor.pushed, charged, [meant(r) for r in sent], slept


def _input(*urls, **kw):
    return {"startUrls": [{"url": u} for u in urls], **kw}


def test_one_page_through_extract_and_charge(monkeypatch):
    pushed, charged, sent, _ = _run(monkeypatch, _input(BASE))
    assert len(pushed) == 1
    want = extract(JSONLD_ONLY, BASE, ["json-ld", "microdata", "opengraph", "rdfa"])
    assert {k: pushed[0][k] for k in want} == want
    assert pushed[0]["url"] == BASE and pushed[0]["status"] == 200
    assert charged == [("page-extracted", 1)]
    assert sent == [ROBOTS, BASE]


def test_blocked_refused_and_malformed_pages_give_valid_rows_and_only_extracted_pages_are_charged(monkeypatch):
    urls = [
        "https://example.invalid/private/red",
        "https://example.invalid/widgets/broken",
        "https://example.invalid/widgets/moved",
    ]
    pushed, charged, sent, slept = _run(monkeypatch, _input(*urls))
    blocked, broken, moved = pushed
    assert blocked["error"] == "blocked by robots.txt" and blocked["status"] == 0
    assert broken["error"].startswith("json-ld:") and broken["types"] == ["Product"]
    assert moved["status"] == 0 and "non-public address (169.254.169.254)" in moved["error"]
    assert charged == [("page-extracted", 1)]
    assert "https://example.invalid/private/red" not in sent and sent.count(ROBOTS) == 1
    assert len(slept) == len(sent) - 1  # the limiter ran before every request after the first


def test_robots_off_max_pages_and_formats(monkeypatch):
    urls = ["https://example.invalid/private/red", BASE, "https://example.invalid/widgets/broken"]
    pushed, _, sent, _ = _run(monkeypatch, _input(*urls, respectRobotsTxt=False, maxPages=2, formats=["opengraph"]))
    assert [r["url"] for r in pushed] == urls[:2]
    assert all(r["jsonld"] == [] and r["types"] == [] for r in pushed)
    assert ROBOTS not in sent


@pytest.mark.parametrize("given, want", [(0, 1), (-3, 1), ("x", 30), (None, 30), (5000, 120)])
def test_max_requests_per_minute_is_clamped(monkeypatch, given, want):
    pushed, _, _, _ = _run(monkeypatch, _input(BASE, maxRequestsPerMinute=given))  # a bad value never crashes
    assert len(pushed) == 1
    main = sys.modules["my_actor.main"]
    assert main._clamp(given, 30, main.MAX_RPM) == want


def test_max_pages_zero_still_reads_one_page(monkeypatch):
    pushed, _, _, _ = _run(monkeypatch, _input(BASE, "https://example.invalid/widgets/broken", maxPages=0))
    assert [r["url"] for r in pushed] == [BASE]


def test_start_urls_are_normalised_and_bad_or_repeated_ones_skipped_with_a_warning(monkeypatch):
    raw = [
        "https://example.invalid/widgets/über",  # non-ASCII: percent-encoded, valid against the contract
        "https://example.invalid/widgets/%C3%BCber",  # the same URL once normalised: a repeat
        "not a url",
        "ftp://example.invalid/x",
    ]
    pushed, _, _, _ = _run(monkeypatch, _input(*raw, respectRobotsTxt=False))
    assert [r["url"] for r in pushed] == ["https://example.invalid/widgets/%C3%BCber"]
    assert pushed[0]["status"] == 200 and pushed[0]["types"]
    assert len(FakeActor.warnings) == 3 and "repeated" in FakeActor.warnings[0]


def test_a_3000_deep_jsonld_page_gives_a_row_and_the_run_continues(monkeypatch):
    pushed, charged, _, _ = _run(monkeypatch, _input("https://example.invalid/widgets/deep", BASE))
    assert [r["url"] for r in pushed] == ["https://example.invalid/widgets/deep", BASE]
    assert pushed[0]["types"] == ["Thing"] and pushed[0]["error"] is None
    assert len(charged) == 2


def test_an_unexpected_failure_gives_a_failed_row_and_the_run_continues(monkeypatch):
    def explode(html, base_url, formats):
        if "broken" in base_url:
            raise RuntimeError("boom")
        return extract(html, base_url, formats)

    urls = ["https://example.invalid/widgets/broken", BASE]
    pushed, charged, _, _ = _run(monkeypatch, _input(*urls), extract_with=explode)
    assert pushed[0]["status"] == 0 and pushed[0]["error"] == "failed: RuntimeError: boom"
    assert pushed[1]["url"] == BASE and charged == [("page-extracted", 1)]


def test_a_bare_redirect_gives_an_error_row_and_no_charge(monkeypatch):
    pushed, charged, _, _ = _run(monkeypatch, _input("https://example.invalid/widgets/bare"))
    assert pushed[0]["status"] == 302 and pushed[0]["error"] == "redirect without Location"
    assert charged == []


def test_the_run_stops_when_the_charge_limit_is_reached(monkeypatch):
    limit = types.SimpleNamespace(event_charge_limit_reached=True)
    urls = [BASE, "https://example.invalid/widgets/broken"]
    pushed, charged, sent, _ = _run(monkeypatch, _input(*urls), charge_results=[limit])
    assert [r["url"] for r in pushed] == [BASE] and len(charged) == 1
    assert "https://example.invalid/widgets/broken" not in sent
