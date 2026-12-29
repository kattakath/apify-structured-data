# An Apify Actor, from `nix flake init -t github:kattakath/nix-apify#actor`: Apify's python-start template
# (UPSTREAM, NOTICE) plus the nix-apify overlay. The repo is also its own nix-apify consumer, so capped
# cloud test runs of the Actor go through `plan` / `run` and the ledger. No data.
#
# On the fleet's repo shape (github:ismailkattakath/repo-kit, a flake-parts module): the kit owns the
# systems list, the dev shell, treefmt, the generated files (LICENSE, .envrc, .editorconfig, the
# devcontainer, .github/dependabot.yml, .claude/settings.json) and the repo-shape check; this file keeps
# the Actor's own outputs (nix-apify lib.mkConsumer).
#
#   nix run .#<cli> -- actor gen-schemas   → .actor/dataset_schema.json from records/ (the one source)
#   nix run .#<cli> -- actor push          → push-check, then `apify push` via `secret exec` (ask first)
#   nix develop                            → the CLI, the test Python (pytest) and apify-cli on PATH
#   nix run .#write-files                  → regenerate the kit's files (edit the options, never the files)
#   nix flake check                        → the actor check (gen-schemas --check, push-check incl. pytest),
#                                            profiles valid, docs/cli.md and AGENTS.md current, plus the
#                                            kit's treefmt, toolchain-complete, files:<path> and repo-shape
{
  description = "an Apify Actor (nix-apify)";

  inputs = {
    # The fleet's repo shape, and its ONE nixpkgs and flake-parts: follow the kit's, like nix-apify does.
    repo-kit.url = "github:ismailkattakath/repo-kit";
    nixpkgs.follows = "repo-kit/nixpkgs";
    flake-parts.follows = "repo-kit/flake-parts";
    # nix-apify on the same kit, so the whole lock holds one repo-kit and one nixpkgs.
    nix-apify = {
      url = "github:kattakath/nix-apify";
      inputs.repo-kit.follows = "repo-kit";
    };
  };

  outputs =
    inputs@{
      nixpkgs,
      flake-parts,
      repo-kit,
      nix-apify,
      ...
    }:
    let
      inherit (nixpkgs) lib;
      inherit ((lib.importTOML ./harness.toml).consumer) cli;
      tools =
        pkgs:
        nix-apify.lib.mkConsumer {
          inherit pkgs;
          harness = ./harness.toml;
          actor = true; # checks.actor: gen-schemas --check + push-check; packages.test-python
          # what tests/ import beside pytest: the Actor's own deps (requirements.txt pins the same versions)
          # and jsonschema with its format checkers, so `uri` and `date-time` are really enforced
          testPythonPackages = ps: [
            ps.extruct
            ps.httpx
            ps.jsonschema
            ps.rfc3339-validator
            ps.rfc3986-validator
          ];
          # secretItems = { APIFY_TOKEN = "apify:api.apify.com:token"; };  # Keychain item NAME apps.refresh reads via `secret exec`
        };
    in
    flake-parts.lib.mkFlake { inherit inputs; } {
      # systems: the kit's list (repo-kit lib/systems.nix).
      imports = [ repo-kit.flakeModules.default ];

      repoKit = {
        name = "apify-structured-data";
        # NOTICE: the overlay is MIT; the upstream python-start files keep their ISC notice there.
        license = {
          spdx = "MIT";
          year = "2026";
          holder = "Ismail Kattakath";
        };
        claude.enable = true;
        shape.enable = true;
        # The Dockerfile's FROM is pinned by digest; this entry moves the pin (the kit adds the 7-day cooldown).
        dependabot.updates = [
          {
            package-ecosystem = "docker";
            directory = "/";
            schedule.interval = "weekly";
          }
        ];
      };

      perSystem =
        { pkgs, ... }:
        let
          t = tools pkgs;
        in
        {
          packages = t.packages // {
            default = t.packages.${cli};
          };
          apps = t.apps // {
            default = t.apps.${cli};
          };
          inherit (t) checks;
          repoKit = {
            devPackages = [
              t.packages.${cli}
              t.packages.test-python
              pkgs.apify-cli # `apify run` locally (no cost)
              pkgs.git
            ];
            requiredBins = [
              cli
              "apify"
              "git"
            ];
            shellHook = ''export PRJ_ROOT="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"'';
          };
        };
    };
}
