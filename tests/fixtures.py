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
