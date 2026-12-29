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

Pay per event, with one event, `page-extracted`: an HTML page received with an HTTP status below 400 and
extracted. Blocked, refused, unreachable, non-HTML, oversized and error pages get a row but are not
charged. When the run's charge limit is reached, the Actor stops fetching. Pricing is currently off, so
the Actor is free apart from Apify's platform usage.

## Limits

- **No crawling:** only the start URLs are fetched (up to `maxPages`). Pages that build their structured
  data with JavaScript are not rendered, so data injected client-side is missed.
- **Start URLs** are normalised (an international host becomes punycode, a non-ASCII path is
  percent-encoded). Anything that is not an absolute http(s) URL, and repeats, are skipped with a warning
  in the log and get no row.
- **Redirects** are followed by the Actor itself, at most 5. Every hop, the start URL included, must be
  http(s), must resolve only to public addresses (never loopback, private, link-local or reserved ones), and
  must be allowed by that hop's own robots.txt. A refused hop gives a row with `status` 0 and an `error`
  starting "refused". More than 5 redirects give "too many redirects"; a redirect with no `Location` gives
  "redirect without Location" (not charged). Public means globally routable: shared (100.64.0.0/10) and
  other special-purpose ranges are refused too.
- **DNS rebinding:** each request connects to the address that was checked, never to a second lookup of
  the name, so a DNS server that answers differently the second time cannot get past the check. The Host
  header and the TLS certificate check still use the name. Each request uses a new connection and sends no
  cookies.
- **robots.txt** is fetched once per origin, following at most 5 redirects and reading at most 500 KiB. A
  missing file (4xx) allows everything. An unreachable one (5xx, a network error, or too many redirects)
  disallows everything, as RFC 9309 allows. A blocked page gives `status` 0 and "blocked by robots.txt".
  `respectRobotsTxt: false` skips robots.txt, never the address check.
- **Bounds:** each request must complete within 60 seconds. Only HTML (`text/html`,
  `application/xhtml+xml`, or no content type) is read; anything else gives "not HTML: <type>". A page over
  5 MB is not extracted.
- **Errors:** a page that cannot be fetched gives `status` 0 and an `error` starting "fetch failed". An
  HTTP error gives its status and "HTTP <status>". A malformed block in one syntax sets `error` (for
  example "json-ld: ...") while the other syntaxes are still extracted. Any other failure on one page gives
  a row with an `error` starting "failed" and the run goes on.
- **RDFa:** only RDFa nodes with a type are kept, and they go into `jsonld`. Untyped RDFa (usually the
  Open Graph tags again) is dropped, and so are blank-node ids.
- **Rate:** requests are sent one at a time, robots.txt fetches and redirect hops included, never faster
  than `maxRequestsPerMinute`.

## Legal

This Actor reads the structured data that pages publish for machines. You are responsible for using it in
line with each target site's terms and the law where you operate, including data-protection law if a page
carries personal data.
