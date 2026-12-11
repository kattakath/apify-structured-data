"""Offline tests of the SDK-free extraction (run by `actor push-check` and `nix flake check`)."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fixtures import (
    ALL_FORMATS,
    BASE,
    DEEP_JSONLD,
    JSONLD_ONLY,
    MALFORMED_JSONLD,
    MICRODATA_ONLY,
    NONE,
    OG_ONLY,
    RDFA_ONLY,
)
from jsonschema import Draft202012Validator, FormatChecker

from my_actor.extract import extract, failed_record, page_record

CONTRACT = json.loads(
    (Path(__file__).parent.parent / "records" / "structured_page.v1.json").read_text(encoding="utf-8")
)
VALIDATOR = Draft202012Validator(CONTRACT, format_checker=FormatChecker())
WHEN = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
PAGES = [JSONLD_ONLY, MICRODATA_ONLY, OG_ONLY, NONE, MALFORMED_JSONLD, RDFA_ONLY]


def test_jsonld_only():
    out = extract(JSONLD_ONLY, BASE, ALL_FORMATS)
    assert out["error"] is None
    assert [item.get("@type") for item in out["jsonld"]] == ["Product", None]  # second block is an @graph
    assert out["types"] == ["BreadcrumbList", "ItemPage", "Offer", "Product", "WebPage"]
    assert out["microdata"] == [] and out["opengraph"] == {}


def test_microdata_only():
    out = extract(MICRODATA_ONLY, BASE, ALL_FORMATS)
    assert out["error"] is None
    assert out["microdata"] == [
        {"@type": "Product", "@context": "https://schema.org", "name": "Blue widget",
         "offers": {"@type": "Offer", "price": "9.99"}},
    ]  # fmt: skip
    assert out["types"] == ["Offer", "Product"]  # http:// and https:// schema.org both count
    assert out["jsonld"] == [] and out["opengraph"] == {}


def test_opengraph_only():
    out = extract(OG_ONLY, BASE, ALL_FORMATS)
    assert out["error"] is None
    assert out["opengraph"] == {
        "og:title": "Blue widget",
        "og:type": "product",
        "og:url": "https://example.invalid/widgets/blue",
        "og:image": ["https://example.invalid/img/blue-1.png", "https://example.invalid/img/blue-2.png"],
    }
    assert out["types"] == []  # og:type is not a schema.org type
    assert out["jsonld"] == []  # the OG tags' RDFa triples are untyped, so they are not folded in
    assert out["microdata"] == []


def test_no_structured_data():
    out = extract(NONE, BASE, ALL_FORMATS)
    assert out == {"types": [], "jsonld": [], "microdata": [], "opengraph": {}, "error": None}


def test_malformed_jsonld_sets_error_and_keeps_the_other_formats():
    out = extract(MALFORMED_JSONLD, BASE, ALL_FORMATS)
    assert out["error"] is not None and out["error"].startswith("json-ld:")
    assert out["jsonld"] == []
    assert out["opengraph"] == {"og:title": "Blue widget"}
    assert out["types"] == ["Product"]  # from the microdata, which still parsed


def test_rdfa_typed_nodes_fold_into_jsonld_deterministically():
    out = extract(RDFA_ONLY, BASE, ALL_FORMATS)
    assert out["error"] is None
    assert out["jsonld"] == [
        {"@type": ["https://schema.org/Product"], "https://schema.org/name": [{"@value": "Blue widget"}]},
    ]  # blank-node @id dropped; the page's untyped rdfa#usesVocabulary node dropped
    assert out["types"] == ["Product"]
    assert extract(RDFA_ONLY, BASE, ALL_FORMATS) == out


def test_a_3000_deep_jsonld_block_does_not_exhaust_the_stack():
    out = extract(DEEP_JSONLD, BASE, ALL_FORMATS)
    assert out["types"] == ["Thing"] and out["error"] is None


def test_formats_select_what_is_extracted():
    out = extract(MALFORMED_JSONLD, BASE, ["opengraph"])
    assert out == {"types": [], "jsonld": [], "microdata": [], "opengraph": {"og:title": "Blue widget"},
                   "error": None}  # fmt: skip
    assert extract(RDFA_ONLY, BASE, ["json-ld"])["jsonld"] == []


def test_unknown_format_is_refused():
    with pytest.raises(ValueError, match="microformat"):
        extract(NONE, BASE, ["microformat"])


@pytest.mark.parametrize("page", PAGES)
def test_every_page_record_validates_against_the_contract(page):
    record = page_record(BASE, 200, extract(page, BASE, ALL_FORMATS), fetched_at=WHEN)
    VALIDATOR.validate(record)
    assert record["url"] == BASE and record["status"] == 200 and record["fetched_at"] == "2026-01-02T03:04:05Z"


def test_failed_record_validates_against_the_contract():
    record = failed_record(BASE, 0, "blocked by robots.txt", fetched_at=WHEN)
    VALIDATOR.validate(record)
    assert record["types"] == [] and record["error"] == "blocked by robots.txt"


def test_the_validator_really_checks_formats():
    bad = page_record("not a uri", 200, extract(NONE, BASE, ALL_FORMATS), fetched_at=WHEN)
    assert not VALIDATOR.is_valid(bad)
    bad = page_record(BASE, 200, extract(NONE, BASE, ALL_FORMATS), fetched_at=WHEN) | {"fetched_at": "yesterday"}
    assert not VALIDATOR.is_valid(bad)
