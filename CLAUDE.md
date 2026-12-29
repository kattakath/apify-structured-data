# structured-data (the Structured Data Extractor Apify Actor, built with nix-apify)

An Apify Actor that fetches a list of pages and returns each page's JSON-LD, microdata, Open Graph and
RDFa, plus the schema.org types they declare, as one `structured_page.v1` record per page. It is the first
Actor produced with nix-apify's `templates.actor`. AGENTS.md is GENERATED from this file plus the profile
list: after editing either, run `structured-data claude-md` and commit both (`nix flake check` fails on drift).

## Layout

- **Apify's python-start template** (the files `UPSTREAM` lists, from the commit `NOTICE` names):
  `Dockerfile`, `requirements.txt`, `.actor/actor.json`, `.actor/input_schema.json`,
  `.actor/output_schema.json`; this repo has edited them (they are ours after `nix flake init`). Apify's own
  agent guidance for them is
  https://github.com/apify/actor-templates/blob/a54e6087056a6b4cb058484d172b3d3fe60c58a4/templates/python-start/AGENTS.md
  (the template's AGENTS.md at that commit); where it says `apify push`, use `actor push`.
- **nix-apify overlay:**
  - `my_actor/main.py`: the SDK entry point (input, the Fetcher per start URL, `Actor.push_data` of the
    record, `await charge("page-extracted")` per extracted page, stop at the charge limit);
  - `my_actor/extract.py`: SDK-free extraction (extruct) and the record builders;
  - `my_actor/polite.py`: SDK-free fetching (httpx): URL normalisation, address check, robots.txt, rate
    ceiling, hand-followed redirects, bounded reads;
  - `my_actor/charge.py`: pay-per-event, off by default;
  - `actor.toml` (manifest), `records/structured_page.v1.json` (the record contract);
  - `tests/` (offline, synthetic `example.invalid` pages), `harness.toml` + `actors/` (capped cloud test runs).
- **repo-kit** (`repoKit` in `flake.nix`, the fleet's repo shape): the systems list, the dev shell, treefmt
  and the generated `LICENSE`, `.envrc`, `.editorconfig`, `.devcontainer/`, `.github/dependabot.yml` and
  `.claude/settings.json`. Change the options, then `nix run .#write-files`; never hand-edit those files.
  `arm-dependabot.yml`, `status-labels.yml` and `update-flake-lock.yml` are repo-kit's template callers.

## Rules

- **The record contract is the one source of the output shape:** after changing
  `records/structured_page.v1.json`, run `structured-data actor gen-schemas`; never hand-edit
  `.actor/dataset_schema.json`.
- **Logic goes in `my_actor/extract.py` or `my_actor/polite.py`, SDK-free,** with an offline test in
  `tests/`; `my_actor/main.py` only wires the SDK and the network.
- **Dependencies are pinned twice, on purpose:** `requirements.txt` (the image, pip) pins exactly the
  versions of extruct, httpx and rfc3986-validator that `flake.nix` `testPythonPackages` gives the tests
  (nixpkgs, `flake.lock`); bump both together. `apify` is pinned exactly too, but no test runs it (it is not
  in nixpkgs). Transitive dependencies are not pinned yet, and that is
  OVERDUE: build 0.1.1 was pushed without it. At the next `actor push`, capture the built image's `pip
  freeze` (the Dockerfile prints it) and pin it. The watcher is the open issue
  https://github.com/kattakath/nix-apify/issues/10 (a push-check gate that refuses an unfrozen
  requirements.txt; not built yet). When it ships, the next push cannot skip the freeze.
- **Fetching is polite and bounded in `my_actor/polite.py`:** no automatic redirects; every hop is
  address-checked (public addresses only), robots-checked and rate-limited; 60 s per request, 5 MB per
  page, 500 KiB per robots.txt, HTML only. Keep it that way.
- **Push only through the gate:** `nix run .#structured-data -- actor push` (push-check, then `apify push`
  with the token read by Keychain item NAME). Never a raw `apify push`; ask the operator first either way.
  `secret` is the operator's own tool, not a Nix package: it must be on your PATH (run from your shell
  or `nix develop`).
- **Paid commands** (`structured-data run`, `structured-data refresh`, `nix run .#refresh`) spend money:
  ask the operator first. A test run of this Actor is capped (`profile add --mode compute`,
  `actors/README.md`).
- **No data in this repo:** raw rows, records and rejects live under `$STRUCTURED_DATA_DATA`; the ledger
  and plans under `$STRUCTURED_DATA_STATE`. Fixtures are synthetic (`example.invalid`).
- **A Store listing** needs `structured-data actor publish-check` green: README sections,
  `[publish] intent = "store"`, `generic = true`, pricing enabled with every event priced, no
  personal-data field names.

The full command reference is `docs/cli.md` (generated: `structured-data cli spec --format md`).
