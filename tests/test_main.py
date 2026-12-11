"""The entry point, offline: main() fetches each start URL, pushes one contract-valid record per page from
extract() and charges one `page-extracted` per extracted page. The SDK and the HTTP client are stand-ins
(they exist only in the image); robots.txt and the rate limit are exercised through them."""

import asyncio
import importlib
import json
import sys
import types
from pathlib import Path

from fixtures import BASE, JSONLD_ONLY, MALFORMED_JSONLD
from jsonschema import Draft202012Validator, FormatChecker

CONTRACT = json.loads(
    (Path(__file__).parent.parent / "records" / "structured_page.v1.json").read_text(encoding="utf-8")
)
VALIDATOR = Draft202012Validator(CONTRACT, format_checker=FormatChecker())

PAGES = {
    BASE: (200, JSONLD_ONLY),
    "https://example.invalid/widgets/broken": (200, MALFORMED_JSONLD),
    "https://example.invalid/private/red": (200, JSONLD_ONLY),
    "https://example.invalid/robots.txt": (200, "User-agent: *\nDisallow: /private/\n"),
}


class FakeActor:
    pushed: list = []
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

    log = types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)


class FakeClient:
    requested: list = []

    def __init__(self, **kw):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, url, **kw):
        FakeClient.requested.append(url)
        if "unreachable" in url:
            raise FakeHTTPError("connection refused")
        status, text = PAGES.get(url, (404, "not found"))
        return types.SimpleNamespace(status_code=status, text=text, url=url)


class FakeHTTPError(Exception):
    pass


class FakeInvalidURL(Exception):  # like httpx: not an HTTPError subclass
    pass


def _run(monkeypatch, actor_input):
    monkeypatch.setitem(sys.modules, "apify", types.SimpleNamespace(Actor=FakeActor()))
    fake_httpx = types.SimpleNamespace(AsyncClient=FakeClient, HTTPError=FakeHTTPError, InvalidURL=FakeInvalidURL)
    monkeypatch.setitem(sys.modules, "httpx", fake_httpx)
    monkeypatch.delitem(sys.modules, "my_actor.main", raising=False)
    main = importlib.import_module("my_actor.main")
    charged = []

    async def charge(event, count=1):
        charged.append((event, count))

    async def no_sleep(seconds):
        pass

    monkeypatch.setattr(main, "charge", charge)
    monkeypatch.setattr(main, "SLEEP", no_sleep)
    FakeActor.pushed, FakeActor.actor_input, FakeClient.requested = [], actor_input, []
    asyncio.run(main.main())
    return FakeActor.pushed, charged


def test_one_page_through_extract_and_charge(monkeypatch):
    pushed, charged = _run(monkeypatch, {"startUrls": [{"url": BASE}]})
    from my_actor.extract import extract

    assert len(pushed) == 1
    record = pushed[0]
    VALIDATOR.validate(record)
    want = extract(JSONLD_ONLY, BASE, ["json-ld", "microdata", "opengraph", "rdfa"])
    assert {k: record[k] for k in want} == want
    assert record["url"] == BASE and record["status"] == 200
    assert charged == [("page-extracted", 1)]
    assert FakeClient.requested == ["https://example.invalid/robots.txt", BASE]


def test_robots_blocked_and_malformed_pages_still_give_valid_records(monkeypatch):
    urls = ["https://example.invalid/private/red", "https://example.invalid/widgets/broken"]
    pushed, charged = _run(monkeypatch, {"startUrls": [{"url": u} for u in urls]})
    for record in pushed:
        VALIDATOR.validate(record)
    blocked, broken = pushed
    assert blocked["error"] == "blocked by robots.txt" and blocked["status"] == 0
    assert broken["error"].startswith("json-ld:") and broken["types"] == ["Product"]
    assert charged == [("page-extracted", 1)]  # only the page that was fetched and extracted
    assert "https://example.invalid/private/red" not in FakeClient.requested
    assert FakeClient.requested.count("https://example.invalid/robots.txt") == 1  # cached per origin


def test_robots_off_max_pages_and_formats(monkeypatch):
    urls = ["https://example.invalid/private/red", BASE, "https://example.invalid/widgets/broken"]
    pushed, _ = _run(
        monkeypatch,
        {"startUrls": [{"url": u} for u in urls], "respectRobotsTxt": False, "maxPages": 2, "formats": ["opengraph"]},
    )
    assert [r["url"] for r in pushed] == urls[:2]
    assert all(r["jsonld"] == [] and r["types"] == [] for r in pushed)
    assert "https://example.invalid/robots.txt" not in FakeClient.requested


def test_fetch_failures_and_http_errors_give_records_and_no_charge(monkeypatch):
    urls = [
        "https://example.invalid/widgets/unreachable",
        "https://example.invalid/widgets/bad url",  # not a URI: skipped with a warning, no record
        "https://example.invalid/widgets/missing",
        "https://example.invalid/widgets/missing",  # a duplicate is fetched once
    ]
    pushed, charged = _run(monkeypatch, {"startUrls": [{"url": u} for u in urls], "respectRobotsTxt": False})
    for record in pushed:
        VALIDATOR.validate(record)
    assert [(r["status"], r["error"].split(":")[0]) for r in pushed] == [(0, "fetch failed"), (404, "HTTP 404")]
    assert FakeClient.requested == [urls[0], urls[2]]
    assert charged == []


def test_an_invalid_url_the_client_refuses_is_skipped_not_fatal(monkeypatch):
    original = FakeClient.get

    async def refuse(self, url, **kw):
        if url.endswith("/refused"):
            FakeClient.requested.append(url)
            raise FakeInvalidURL("invalid URL")
        return await original(self, url, **kw)

    monkeypatch.setattr(FakeClient, "get", refuse)
    urls = ["https://example.invalid/refused", BASE]
    pushed, charged = _run(monkeypatch, {"startUrls": [{"url": u} for u in urls], "respectRobotsTxt": False})
    assert [r["url"] for r in pushed] == [BASE]
    assert charged == [("page-extracted", 1)]
