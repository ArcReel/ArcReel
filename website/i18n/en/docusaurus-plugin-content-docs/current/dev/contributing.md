---
id: contributing
title: Contributing guide
description: Set up an ArcReel local development environment, run gate checks, and follow branch, commit, and release conventions.
sidebar_position: 2
custom_edit_url: https://github.com/ArcReel/ArcReel/blob/main/CONTRIBUTING.md
---

# Contributing guide {#contributing}

Code contributions, bug reports, and feature proposals are welcome.

- Pull requests whose main goal is to promote a commercial service (such as adding a vendor integration for promotion or inserting promotional links) will be closed. Contact `support@arc-reel.com` for partnerships.
- Issues labeled `ready-for-agent` already carry implementation specs for the maintainers' coding Agent. External PRs for them will be closed.
- Open an issue to discuss new features or large changes before implementing them.
- Contributors must sign the CLA before merge. CLA Assistant posts the signing link on your PR.

[`AGENTS.md`](https://github.com/ArcReel/ArcReel/blob/main/AGENTS.md) at the repository root (`CLAUDE.md` links to it) is the entry point for coding Agents, indexing gate commands, test selection, and doc rules. This page covers what human contributors need for local setup, testing, and releases.

## Local development environment {#local-development}

Install Python 3.14+, Node.js 26.14.0+, `uv`, and `pnpm` before starting (`ffmpeg` is installed via the Python dependency `imageio-ffmpeg`). Linux, macOS, and Windows are supported for development (use Linux, WSL2, or Docker for production).

If you use Claude Code on Windows and Git checked out symlinks as plain files, enable Developer Mode in Windows Settings and clone onto a local NTFS drive with symlinks enabled:

```powershell
git clone -c core.symlinks=true https://github.com/ArcReel/ArcReel.git ArcReel-links
cd ArcReel-links
(Get-Item CLAUDE.md).LinkType  # Should return SymbolicLink
```

Install dependencies and start the dev servers:

```bash
# Install backend and frontend dependencies
uv sync
cd frontend && pnpm install && cd ..

# Install pre-commit hooks (ruff / eslint / actionlint / zizmor)
uv run --project .github/hooks --locked pre-commit install

# Initialize the database
uv run alembic upgrade head

# Start the backend (terminal 1)
# Always pass --reload-dir so watchfiles does not scan node_modules, .venv, or .git
uv run uvicorn server.app:app --reload --reload-dir server --reload-dir lib --port 1241

# On native Windows, omit --reload and restart manually after code edits:
# uvicorn with --reload switches to an event loop on Windows that cannot spawn Agent subprocesses
uv run uvicorn server.app:app --port 1241

# Start the frontend (terminal 2) and open http://localhost:5173
cd frontend && pnpm dev
```

When developing across multiple git worktrees, never point two backend instances at the main checkout's default `projects/` data root. Stop the first instance, copy an isolated data directory, and set `ARCREEL_DATA_DIR` for manual debugging to avoid SQLite lock and migration conflicts.

### Documentation site {#docs-site}

The documentation site lives under `website/` with its own `pnpm` lockfile and pinned Node.js version in `website/.node-version`.

```bash
cd website
pnpm install --frozen-lockfile
pnpm start                 # Local preview (automatically syncs root CONTRIBUTING.md)
pnpm check                 # Type, formatting, translation sync, and consistency checks
pnpm build                 # Build Chinese and English locales and verify links and anchors
```

Site search works only in production builds; run `pnpm serve` after `pnpm build` to test it.

### Desktop app packaging {#desktop-packaging}

If you only want to install and use ArcReel, download a pre-built installer from [GitHub Releases](https://github.com/ArcReel/ArcReel/releases/latest) instead of packaging from source.

The desktop shell lives under `desktop/` and supports Windows (x64) and macOS (Apple Silicon `arm64`). Build each installer natively on its target OS and architecture. Cross-compiling is not supported because `bundle_runtime.py` installs native Python wheels alongside the embedded Python and standalone Pi runtimes for the host platform.

From the repository root, install dependencies and build the installer (requires Node.js 26.14.0+, `pnpm`, and `uv`):

```bash
# 1. Install frontend and desktop dependencies
pnpm --dir frontend install --frozen-lockfile
pnpm --dir desktop install --frozen-lockfile

# 2. Build the frontend and assemble the embedded runtime under desktop/staging/runtime
pnpm --dir desktop package:runtime

# 3. Package the desktop installer under desktop/dist/
pnpm --dir desktop package
```

`package:runtime` downloads pinned `python-build-standalone` and standalone Pi archives from GitHub into `desktop/.cache/downloads`. In restricted networks, pre-download both archives, build the frontend, and assemble the runtime directly (Python, pnpm, uv, and Electron packaging dependencies still require network access or local caches):

```bash
pnpm --dir frontend build
uv run --no-project --python 3.14 python desktop/scripts/bundle_runtime.py \
  --out-dir desktop/staging/runtime --include-frontend \
  --pbs-archive <pbs-archive-path> --pi-archive <pi-archive-path>
```

Output artifacts and signing behavior:

- **Windows (x64).** Produces `desktop/dist/ArcReel-<version>-x64-setup.exe` (NSIS installer, unsigned by default).
- **macOS (Apple Silicon `arm64`).** Produces `desktop/dist/ArcReel-<version>-arm64.dmg` and `ArcReel-<version>-arm64-mac.zip`. Without `MACOS_IDENTITY`, the build defaults to ad-hoc signing. Without Apple notarization environment variables, notarization is skipped.

Verify the packaged output after building:

```bash
pnpm --dir desktop verify:packaged
pnpm --dir desktop smoke:packaged
# macOS DMG smoke test: pnpm --dir desktop smoke:packaged --dmg
```

To test the Windows NSIS installer flow as well, run `pnpm --dir desktop smoke:packaged --installer` only in a clean test environment where ArcReel is not installed. That mode performs a real silent per-user install and uninstall and can remove an existing ArcReel installation on the machine.

## Testing {#testing}

Run `uv run python scripts/gate.py --changed` during development and add `--full` before pushing to verify all affected domains. Incremental backend checks reuse shared `testmon` seed caches (default `~/.cache/arcreel/testmon-seeds/`, overridable with `ARCREEL_TESTMON_SEED_DIR`) so new worktrees inherit recent parent baselines. For domain rules and test commands, see [`docs/agents/testing.md`](https://github.com/ArcReel/ArcReel/blob/main/docs/agents/testing.md).

Pull requests and pushes to `main` select CI jobs by changed domain. Frontend or backend changes require `e2e-live` to pass. Nightly and weekly workflows run the full live suite, container health checks, and the database compatibility matrix.

### Full-stack frontend live tests {#frontend-page-tests}

`frontend/e2e/live/` runs Playwright end-to-end tests against an isolated backend and the current frontend build:

```bash
cd frontend
pnpm exec playwright install chromium
pnpm e2e:live
```

Set `E2E_WORKERS` to adjust worker concurrency (default 3 locally, 2 in CI), `E2E_PORT` to pin a single worker to one port, and `E2E_OUTPUT_DIR` to separate output folders when running suites in parallel (default `frontend/test-results`). For manual UI checks, start an isolated instance with `scripts/local_instance.py start` and attach screenshots or recordings to your PR.

## Dependency management {#dependency-management}

Follow [`docs/agents/dependencies.md`](https://github.com/ArcReel/ArcReel/blob/main/docs/agents/dependencies.md) when adding or upgrading dependencies.

## Documentation maintenance {#docs-maintenance}

The [documentation site](https://docs.arc-reel.com/en/) publishes Chinese source files from `website/docs/` and English translations from `website/i18n/en/`. Root `CONTRIBUTING.md` syncs automatically into `website/docs/dev/contributing.md` via `website/scripts/sync-contributing.mjs` during preview and build. When editing public docs, README files, this guide, or site UI strings, update both locales in the same PR and run `pnpm --dir website check`.

### Page responsibilities {#page-responsibilities}

- **README.** Product overview, public examples, and the shortest path to run ArcReel.
- **User guide (`guide/`).** Onboarding tutorial and task guides for creators.
- **Operations (`ops/`).** Deployment, remote access, backups and upgrades, object storage, and database migration for operators.
- **Developer docs (`dev/`).** Local setup, architecture boundaries, and extension points, paired with `GLOSSARY.md` and `docs/adr/`.

### Writing conventions {#writing-conventions}

Update the matching documentation in the same PR whenever user-visible behavior changes. Every H1 through H4 heading on the docs site (except root `CONTRIBUTING.md`) must carry a `{#kebab-case-id}` anchor that matches across Chinese and English. Whenever you rename or add a heading in `CONTRIBUTING.md`, update the `ANCHORS` map in `website/scripts/sync-contributing.mjs`.

Before publishing screenshots, videos, or examples, strip credentials, private URLs, personal information, and private project data, and verify you have rights to publish all sample material.

## Workflow {#workflow}

### Branching strategy (trunk-based) {#branching-strategy}

`main` is the only long-lived branch. Start all work from the latest `main` on a short-lived branch and merge through a pull request. Never push directly to `main`.

### Branch naming {#branch-naming}

Use `<type>/<slug>` with a lowercase kebab-case slug:

- `feat/`: new features (for example `feat/reference-video-backend`)
- `fix/`: bug fixes (for example `fix/queue-lease-timeout`)
- `refactor/`: refactors (for example `refactor/session-actor`)
- `docs/`: documentation updates (for example `docs/ops-guides`)
- `chore/`: build, tooling, or cleanup (for example `chore/freeze-versions`)
- `ci/`: CI changes (for example `ci/testing-discipline`)
- `test/`: test-only changes

### Short-lived branches {#short-lived-branches}

Keep branches under three days from creation to merge. Split large efforts into smaller verifiable PRs or rebase regularly onto `main`.

### Squash merge {#squash-merge}

Merge PRs with GitHub **Squash and merge** into a single commit on `main`, using a PR title that follows the commit convention below.

## Commit convention {#commit-convention}

Follow [Conventional Commits](https://www.conventionalcommits.org/): `type(scope): summary` (`scope` is optional). PR titles feed the changelog directly, so describe user-visible outcomes in product terms instead of internal class names or status codes.

```text
feat(grid): support 12-cell storyboard grid preview
fix(queue): release task lease after worker timeout
docs: split remote access and object storage runbooks
chore: upgrade frontend build dependencies
```

**Do not use breaking-change markers in this repository.** The frontend and backend ship together without a versioned public HTTP API contract. Classify API changes normally as `feat`, `fix`, or `refactor`. Never append `!` after `type` and never add a `BREAKING CHANGE:` footer, or `release-please` will trigger an unintended major version bump.

## Release process {#release-process}

`main` is the 1.x development trunk. Emergency 0.x patches go to the `release/0.40` maintenance branch. On `main`, the release workflow updates the Docker `latest` tag and syncs the public `ArcReel/skills` mirror only for the highest stable version; before cutting a 0.x patch from `release/0.40`, backport `scripts/is-latest-stable.sh` and the `version_guard` checks in `docker-release.yml` so the patch does not overwrite `latest`.

Versions and `CHANGELOG.md` are managed automatically by [release-please](https://github.com/googleapis/release-please) (configured in `.release-please-config.json` and `.github/workflows/release-please.yml`). **Do not edit version numbers in `pyproject.toml` or `frontend/package.json` manually.**

### Release automation workflow {#release-workflow}

1. Pull requests merge into `main` via squash merge.
2. `release-please` opens or updates a `chore(main): release X.Y.Z` PR with the next version and updated `CHANGELOG.md`.
3. The release PR workflow runs `uv lock --upgrade-package arcreel-catalog-data`, locks the latest official model catalog commit, verifies that its built-in provider set matches `BUILTIN_PROVIDER_ENDPOINTS`, and commits `uv.lock` once validation passes.
4. Merging the release PR creates the `vX.Y.Z` tag, publishes the GitHub Release, and runs `scripts/format_release_notes.py` to format the desktop download table and release notes.

### Commit types and version bumps {#commit-type-version-bump}

| Commit type | Version bump | Changelog |
| --- | --- | --- |
| `feat` | minor | New features |
| `fix` | patch | Bug fixes |
| `perf` / `revert` | patch | Performance or reverts |
| `chore` / `ci` / `build` / `test` / `style` / `refactor` / `docs` | None | Hidden |

To manually sync the public skills mirror for a specific released tag (replace `<tag>`, noting that manual dispatch skips the highest-version check):

```bash
gh workflow run sync-public-skills.yml --ref <tag>
```
