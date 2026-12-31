# honua-migrate: agent instructions

Apache-2.0 migration CLI. `src/honua_migrate/` is the `honua-migrate` command (assessment,
planning, code migration, service import); `src/honua_migrate/assessment/` is the read-only
assessment mounted under `honua-migrate assess`. `packages/javascript` and `packages/maui` are separately gated
runtime packages. Default branch is `trunk`.

## Commands (mirror `.github/workflows/ci.yml`)
```bash
python3 -m pip install -e ".[dev]"      # [smoke] for the smoke suite only; [filegdb] needs GDAL
pytest tests --ignore=tests/smoke       # unit tests (CI job)
pytest tests/smoke -v                   # fixture-backed end-to-end pipeline (separate CI job)
ruff check && mypy
python scripts/check_dep_licenses.py    # dependency license guard
python3 scripts/check-okf-bundle.py && python3 scripts/generate-summary.py --check   # docs/ gate
honua-migrate --help                    # or python -m honua_migrate; assess: honua-migrate assess --help
```
JavaScript package: `cd packages/javascript && npm ci && npm test && npm run lint`. The MAUI
tool's .NET gate is the `dotnet` job in `ci.yml`.

## Hard constraints
- Assessment (`honua_migrate.assessment`, `honua-migrate assess`) is strictly read-only against source
  systems: HTTP `GET` only, no write helpers in its HTTP wrappers. Write-capable target
  operations live only under `honua_migrate`, behind a reviewable plan and an explicit apply gate.
- No network telemetry, usage pings, crash uploads or update checks, and no opt-in sink.
  `tests/test_no_telemetry.py` enforces this.
- `AssessmentFootprint.json` is the sole supported handoff into the closed Honua product. Never write
  credentials, tokens, query strings or URL userinfo into the artifact, diagnostics, cache keys
  or logs. Tokens come only from `--token-env VAR`; there is deliberately no `--token` flag.
- Source vendor IP: proprietary formats are clean-room only (published specs, GDAL `OpenFileGDB`; never
  decompile or run licensed vendor software to learn internals), never rehost vendor-licensed data,
  never embed proprietary symbols or fonts, and get counsel sign-off before publishing any
  benchmark. Read `docs/compliance/ip-and-licensing-guardrails.md` before touching a format
  reader or a comparison.

## Conventions
- `diagnostics[].code` is a locked enum across the v0.x schemas. Adding a code needs a schema
  bump plus matching changes to `diagnostics.py`, `entitlements/diagnostics.py` and the
  scanner emitter mappings. `schemas/` is canonical; `src/honua_migrate/assessment/schemas/` is the
  packaged copy, kept in sync by `tests/test_schema_packaging.py`.
- The CLI never prints tracebacks; exit codes are a contract. Read README "Exit codes and
  failure surface" before changing one.
- `report/` is a pure renderer: keep file, network and logging I/O in the command layer.
  `scan filegdb` reads a local `_inventory.json` and never touches the network.
- v0.x schemas may break between minors (`docs/schemas/versioning.md`).
- Commit types are limited to `feat fix chore docs perf deps test ci refactor`
  (`.commitlintrc.json`, enforced on PRs).
- New pages under `docs/` need OKF frontmatter or an exclusion in `docs/okf-bundle.v1.json`,
  and an entry in `docs/SUMMARY.md` (regenerate with `scripts/generate-summary.py`).
- Releases: Release Please (`release-please-config.json`, `.release-please-manifest.json`) and
  PyPI Trusted Publishing. Read `RELEASE.md` before touching versions, tags or
  `scripts/validate_publish_tag.py`.
- Adding a scan backend: `docs/handler-interface.md`. Ownership and legacy-entry removal:
  `docs/ownership-and-deprecation.md`.

<!-- fleet:begin v3 sha256=1179d93681560c84b06e620d785bc6e0c42b09d471f96691644b6e0d2c1fd642 -->
## Fleet rules (all Honua repos)

Generated from the org fleet-rules source; do not edit this block. Start with org skill `honua-system-map`.

1. Author commits as the repository owner's configured git identity. No AI attribution in commits or PR bodies.
2. Use a separate worktree per task, off the default branch, on durable disk. Include current trunk before opening a PR. No shared-checkout edits or git stash; preserve work with commits.
3. Run .NET builds and tests only through the approved remote build-host shims. Never fall back to a local build. See org skill `honua-build-host`.
4. Commit and push completed work; keep existing branches, commits and worktrees until their retention rules permit cleanup.
5. Claim work before starting, reread the issue and current lane rulings, and release the claim after completion. See org skill `honua-dev-loop`.
6. Reserve PR capacity and bundle at least three issues, or use a permitted single-work exception (trunk-red, security-tracker, or main-named). Current caps and exceptions come from current lane rulings.
7. Target the default branch with the repository's PR template and conventional title. Never force-push or use an admin merge.
8. Run pre-PR checks, obtain one independent review of the final head, and resolve every review thread. Merge on green required checks; arm auto-merge where enforced checks support it. See org skill `honua-pr-flow`.
9. Read failed required-check logs and fix in one push. For red trunk, fix forward or revert within the repository's current ruling deadline; see org skills `honua-red-pr` and `honua-trunk-red`.
10. Never commit secrets, deployment identifiers, private repository names or infrastructure details. Security findings belong in the private tracker. Archived repos get no issues or PRs; public instructions name org skills only.
<!-- fleet:end -->
