"""The Actor's extraction logic, SDK-free (nix-apify overlay).

Everything that turns a page into a structured_page.v1 record lives here, with no `import apify`: tests/
run it offline under Nix, while the SDK exists only in the Actor's Docker image. my_actor/main.py pushes
exactly what `page_record` / `failed_record` return, so the image runs the tested code.

Extraction is extruct's, one syntax at a time with errors raised, so a malformed block in one syntax sets
`error` and leaves the others intact:

- `jsonld`: extruct's JSON-LD items as written; plus, when `rdfa` is selected, the RDFa nodes that carry an
  `@type` (extruct's expanded JSON-LD form; blank-node `@id`s dropped so output is deterministic). Untyped
  RDFa nodes are dropped: on most pages they are the Open Graph tags again, already in `opengraph`.
- `microdata`: extruct's uniform (JSON-LD-like) microdata items.
- `opengraph`: one object of the page's `og:*`-style properties; a repeated property becomes a list.
- `types`: sorted unique schema.org types found in jsonld and microdata (`https://schema.org/Product`,
  `schema:Product` and `Product` under a schema.org `@context` all give `Product`). `og:type` is not one.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import extruct

FORMATS = ("json-ld", "microdata", "opengraph", "rdfa")
_SCHEMA_PREFIXES = ("https://schema.org/", "http://schema.org/", "schema:")


def _empty() -> dict[str, Any]:
    return {"types": [], "jsonld": [], "microdata": [], "opengraph": {}, "error": None}


def _syntax(html: str, base_url: str, syntax: str) -> list[dict[str, Any]]:
    out = extruct.extract(html, base_url=base_url, syntaxes=[syntax], errors="strict", uniform=syntax == "microdata")
    return out.get(syntax, [])


def _opengraph(blocks: list[dict[str, Any]]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for block in blocks:
        for key, value in block.get("properties", []):
            if key not in merged:
                merged[key] = value
            elif isinstance(merged[key], list):
                merged[key].append(value)
            else:
                merged[key] = [merged[key], value]
    return merged


def _typed_rdfa(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for node in nodes:
        if "@type" not in node:
            continue
        if str(node.get("@id", "")).startswith("_:"):
            node = {k: v for k, v in node.items() if k != "@id"}
        out.append(node)
    return out


def _is_schema_context(context: Any) -> bool:
    if isinstance(context, str):
        return "schema.org" in context
    if isinstance(context, dict):
        return _is_schema_context(context.get("@vocab"))
    if isinstance(context, list):
        return any(_is_schema_context(c) for c in context)
    return False


def _schema_types(root: Any, found: set[str]) -> None:
    """Add every schema.org type under `root` to `found`. Iterative (an explicit stack), so a hostile page's
    deeply nested JSON-LD cannot exhaust Python's recursion limit."""
    stack: list[tuple[Any, bool]] = [(root, False)]
    while stack:
        node, schema_context = stack.pop()
        if isinstance(node, list):
            stack.extend((item, schema_context) for item in node)
            continue
        if not isinstance(node, dict):
            continue
        if "@context" in node:
            schema_context = _is_schema_context(node["@context"])
        declared = node.get("@type")
        for name in declared if isinstance(declared, list) else [declared]:
            if not isinstance(name, str) or not name:
                continue
            prefix = next((p for p in _SCHEMA_PREFIXES if name.startswith(p)), None)
            if prefix:
                found.add(name[len(prefix) :].strip("/"))
            elif schema_context and ":" not in name and "/" not in name:
                found.add(name)
        stack.extend((value, schema_context) for key, value in node.items() if key not in ("@type", "@context"))


def extract(html: str, base_url: str, formats: list[str]) -> dict[str, Any]:
    """The structured data of `html` (fetched from `base_url`) in the selected `formats`:
    {"types", "jsonld", "microdata", "opengraph", "error"}. A syntax that fails to parse adds
    "<syntax>: <reason>" to `error` (joined by "; ") and contributes nothing; the others still run."""
    unknown = [f for f in formats if f not in FORMATS]
    if unknown:
        raise ValueError(f"unknown format(s) {unknown}; choose from {list(FORMATS)}")
    out = _empty()
    errors = []
    for syntax in FORMATS:
        if syntax not in formats:
            continue
        try:
            items = _syntax(html, base_url, syntax)
        except Exception as e:  # extruct raises whatever its parser raised (ValueError, lxml errors, ...)
            errors.append(f"{syntax}: {type(e).__name__}: {e}")
            continue
        if syntax == "json-ld":
            out["jsonld"] = items + out["jsonld"]
        elif syntax == "microdata":
            out["microdata"] = items
        elif syntax == "opengraph":
            out["opengraph"] = _opengraph(items)
        else:
            out["jsonld"] = out["jsonld"] + _typed_rdfa(items)
    found: set[str] = set()
    _schema_types(out["jsonld"], found)
    _schema_types(out["microdata"], found)
    out["types"] = sorted(found)
    out["error"] = "; ".join(errors) or None
    return out


def _timestamp(when: datetime | None) -> str:
    return (when or datetime.now(UTC)).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def page_record(
    url: str, status: int, extracted: dict[str, Any], *, fetched_at: datetime | None = None
) -> dict[str, Any]:
    """A structured_page.v1 record for a fetched page: `extracted` is what `extract` returned."""
    return {"url": url, "fetched_at": _timestamp(fetched_at), "status": status, **extracted}


def failed_record(url: str, status: int, error: str, *, fetched_at: datetime | None = None) -> dict[str, Any]:
    """A structured_page.v1 record for a page that was not extracted (blocked, unreachable, HTTP error);
    `status` is 0 when no HTTP response was received."""
    return page_record(url, status, _empty() | {"error": error}, fetched_at=fetched_at)
