# Structured Data Extractor

<!-- This README is the Actor's page on Apify. `structured-data actor publish-check` requires each `##`
section below exactly once. Developer notes live in CLAUDE.md. -->

## What it does

Fetches a list of web pages and returns, for each page, the structured data embedded in it: JSON-LD,
microdata, Open Graph and RDFa, plus the sorted list of schema.org types those declare. It is for SEO
audits, catalogue checks and anyone who needs to know what a page tells search engines about itself.

## Input

| Field | Type | Default | Meaning |
|---|---|---|---|
| `startUrls` | list of URLs | (required) | The pages to read. Each is fetched once; links are not followed. |
| `maxPages` | integer, 1–1000 | 10 | The most pages fetched in one run. |
| `formats` | list of `json-ld`, `microdata`, `opengraph`, `rdfa` | all four | The syntaxes to extract. |
| `respectRobotsTxt` | boolean | true | Skip pages the site's robots.txt disallows. |
| `maxRequestsPerMinute` | integer, 1–120 | 30 | A ceiling on the request rate, robots.txt fetches included. |

Example input (schema.org's own public example pages):

```json
{
  "startUrls": [{"url": "https://schema.org/Product"}, {"url": "https://schema.org/Recipe"}],
  "maxPages": 5,
  "formats": ["json-ld", "microdata", "opengraph", "rdfa"]
}
```

## Output

One row per page, in the `structured_page.v1` shape (`records/structured_page.v1.json`; the dataset schema
is generated from it). An example row for a synthetic page:

```json
{
  "url": "https://example.invalid/widgets/blue",
  "fetched_at": "2026-01-02T03:04:05Z",
  "status": 200,
  "types": ["Offer", "Product"],
  "jsonld": [{"@context": "https://schema.org", "@type": "Product", "name": "Blue widget",
              "offers": {"@type": "Offer", "price": "9.99", "priceCurrency": "USD"}}],
  "microdata": [],
  "opengraph": {"og:title": "Blue widget", "og:type": "product"},
  "error": null
}
```

- `jsonld` holds the JSON-LD blocks as written, plus typed RDFa nodes in extruct's expanded JSON-LD form.
- `microdata` holds microdata items in a JSON-LD-like form (`@type`, `@context`, properties).
- `opengraph` is one object of the page's Open Graph properties; a repeated property is a list.
- `types` is every schema.org type found in `jsonld` and `microdata`, sorted, without the
  `https://schema.org/` prefix. `og:type` is not a schema.org type and is not listed.
- `error` is null on success. Otherwise it says why (see Limits).

## Pricing

Pay per event, with one event, `page-extracted`: a page fetched with an HTTP status below 400 and
extracted. Blocked, unreachable and error pages are recorded but not charged. Pricing is currently off,
so the Actor is free apart from Apify's platform usage.

## Limits

- **No crawling:** only the start URLs are fetched. Pages that build their structured data with
  JavaScript are not rendered, so data injected client-side is missed.
- **robots.txt:** a site's robots.txt is fetched once per origin. A missing file (4xx) allows everything.
  An unreachable one (5xx or network error) disallows everything, as RFC 9309 says. A blocked page gives a
  row with `status` 0 and `error` "blocked by robots.txt".
- **Start URLs:** only absolute http(s) URLs are read; anything else, and repeats, are skipped with a
  warning in the log (no row).
- **Redirects** are followed. robots.txt is checked for the start URL only, not for where it redirects.
- **Errors:** a page that cannot be fetched gives `status` 0 and an `error` starting "fetch failed". An
  HTTP error gives its status and `error` "HTTP <status>". A malformed block in one syntax sets `error`
  (for example "json-ld: ...") while the other syntaxes are still extracted.
- **RDFa:** only RDFa nodes with a type are kept, and they go into `jsonld`. Untyped RDFa (usually the
  Open Graph tags again) is dropped, and so are blank-node ids.
- The request rate never exceeds `maxRequestsPerMinute`, and requests are sent one at a time.

## Legal

This Actor reads the structured data that pages publish for machines. You are responsible for using it in
line with each target site's terms and the law where you operate, including data-protection law if a page
carries personal data.
