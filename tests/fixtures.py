"""Synthetic pages for the offline tests: a widget shop at example.invalid (never a real site)."""

BASE = "https://example.invalid/widgets/blue"

JSONLD_ONLY = """<!doctype html>
<html><head><title>Blue widget</title>
<script type="application/ld+json">
{"@context": "https://schema.org", "@type": "Product", "name": "Blue widget",
 "offers": {"@type": "Offer", "price": "9.99", "priceCurrency": "USD"}}
</script>
<script type="application/ld+json">
{"@context": "https://schema.org", "@graph": [
  {"@type": "BreadcrumbList", "itemListElement": []},
  {"@type": ["WebPage", "ItemPage"], "name": "Blue widget page"}]}
</script>
</head><body><h1>Blue widget</h1></body></html>"""

MICRODATA_ONLY = """<!doctype html>
<html><head><title>Blue widget</title></head><body>
<div itemscope itemtype="https://schema.org/Product">
  <span itemprop="name">Blue widget</span>
  <div itemprop="offers" itemscope itemtype="http://schema.org/Offer">
    <span itemprop="price">9.99</span>
  </div>
</div>
</body></html>"""

OG_ONLY = """<!doctype html>
<html><head><title>Blue widget</title>
<meta property="og:title" content="Blue widget">
<meta property="og:type" content="product">
<meta property="og:url" content="https://example.invalid/widgets/blue">
<meta property="og:image" content="https://example.invalid/img/blue-1.png">
<meta property="og:image" content="https://example.invalid/img/blue-2.png">
</head><body><h1>Blue widget</h1></body></html>"""

NONE = """<!doctype html>
<html><head><title>Plain page</title></head><body><p>No structured data here.</p></body></html>"""

MALFORMED_JSONLD = """<!doctype html>
<html><head><title>Blue widget</title>
<meta property="og:title" content="Blue widget">
<script type="application/ld+json">{"@context": "https://schema.org", "@type": "Product", "name": </script>
</head><body>
<div itemscope itemtype="https://schema.org/Product"><span itemprop="name">Blue widget</span></div>
</body></html>"""

RDFA_ONLY = """<!doctype html>
<html><head><title>Blue widget</title></head>
<body vocab="https://schema.org/" typeof="Product">
<span property="name">Blue widget</span>
</body></html>"""

ALL_FORMATS = ["json-ld", "microdata", "opengraph", "rdfa"]

DEEP_JSONLD = (
    '<html><head><script type="application/ld+json">{"@context": "https://schema.org", "@type": "Thing", "x": '
    + '{"a": ' * 3000
    + "1"
    + "}" * 3000
    + "}</script></head><body></body></html>"
)

HTML = {"content-type": "text/html; charset=utf-8"}


async def public_resolver(host, port):
    """A stand-in DNS: every name is a public address, except the ones a test needs to be private."""
    return {"localhost": ["127.0.0.1"], "intranet.invalid": ["10.0.0.7"]}.get(host, ["1.1.1.1"])


def respond(status=200, text="", headers=None, content=None):
    """A route: a fresh httpx.Response per request."""
    import httpx

    def route(request):
        if content is not None:
            return httpx.Response(status, content=content, headers=headers if headers is not None else HTML)
        return httpx.Response(status, text=text, headers=headers if headers is not None else HTML)

    return route


def redirect(location, status=302):
    return respond(status, headers={"location": location})


def meant(request):
    """The URL a request meant: it goes to the checked address (polite.pinned_request), the name in Host."""
    return str(request.url.copy_with(netloc=request.headers["host"].encode("ascii")))


def site(routes, sent=None):
    """An httpx.MockTransport serving `routes` ({url: route}); anything else is a 404. Every request is
    appended to `sent`."""
    import httpx

    def handler(request):
        if sent is not None:
            sent.append(request)
        route = routes.get(meant(request))
        return route(request) if route else httpx.Response(404, text="not found", headers=HTML)

    return httpx.MockTransport(handler)
