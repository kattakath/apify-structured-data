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
  - `my_actor/main.py`: the SDK entry point (input, robots.txt, rate limit, httpx fetch, `Actor.push_data`
    of the record, `await charge("page-extracted")` per extracted page);
  - `my_actor/extract.py`: SDK-free extraction (extruct) and the record builders;
  - `my_actor/polite.py`: SDK-free robots.txt rules and the rate ceiling;
  - `my_actor/charge.py`: pay-per-event, off by default;
  - `actor.toml` (manifest), `records/structured_page.v1.json` (the record contract);
  - `tests/` (offline, synthetic `example.invalid` pages), `harness.toml` + `actors/` (capped cloud test runs).

## Rules

- **The record contract is the one source of the output shape:** after changing
  `records/structured_page.v1.json`, run `structured-data actor gen-schemas`; never hand-edit
  `.actor/dataset_schema.json`.
- **Logic goes in `my_actor/extract.py` or `my_actor/polite.py`, SDK-free,** with an offline test in
  `tests/`; `my_actor/main.py` only wires the SDK and the network.
- **Dependencies are pinned twice, on purpose:** `requirements.txt` (the image, pip) pins the versions of
  extruct and httpx that `flake.nix` `testPythonPackages` gives the tests (nixpkgs, `flake.lock`). Bump both
  together.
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
