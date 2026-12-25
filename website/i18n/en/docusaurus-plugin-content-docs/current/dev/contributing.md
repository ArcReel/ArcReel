---
id: contributing
title: Contributing Guide
sidebar_position: 2
custom_edit_url: https://github.com/ArcReel/ArcReel/blob/main/CONTRIBUTING.md
---

# Contributing Guide {#contributing}

Contributions of code, bug reports, and feature proposals are welcome.

Contributions whose main purpose is to promote a commercial service (for example, adding an integration for one particular service, or adding service recommendations and links to the docs) do not go through the PR process, and such PRs will be closed. For collaboration, contact support@arc-reel.com.

Issues labeled `ready-for-agent` already have implementation notes and are implemented by the maintainers' coding Agent. An external PR will not get them done sooner; it only adds another round of review, so such PRs will be closed.

Before developing a new feature or making a large-scale change, consider opening an issue to discuss the proposal. This helps avoid spending time on a change that may be closed because it takes a different direction.

Before a PR can be merged, its author must sign the CLA. CLA Assistant posts the signing link as a PR comment.

ArcReel assumes that contributors develop with a coding Agent. `AGENTS.md` at the repository root (`CLAUDE.md` is a link to it) is the Agent's entry point; gate commands, test selection, and documentation guides are all linked from there. This page covers only what contributors themselves need to know.

## Local Development Environment {#local-development}

If you use Claude Code on Windows and Git checked out symbolic links as regular files, enable Developer Mode in Windows Settings. Then use Git for Windows to clone the repository into a new directory on a local NTFS volume with symbolic links enabled.

```powershell
git clone -c core.symlinks=true https://github.com/ArcReel/ArcReel.git ArcReel-links
cd ArcReel-links
(Get-Item CLAUDE.md).LinkType  # Should return SymbolicLink
```

```bash
# Prerequisites: Python 3.14+, Node.js 26.14.0+, uv, pnpm (ffmpeg ships with the Python dependency imageio-ffmpeg)
# The documentation site website/ pins its Node version in website/.node-version
# Operating system: Linux / macOS / Windows (Linux/WSL2/Docker is recommended for production)

# Install dependencies
uv sync
cd frontend && pnpm install && cd ..

# Install the pre-commit hooks (ruff / eslint / actionlint / zizmor).
# Run this again if you installed them from the root virtual environment.
uv run --project .github/hooks --locked pre-commit install

# Only if you previously installed pre-push (basedpyright) separately,
# uncomment and run the next line to update the hook's Python path.
# uv run --project .github/hooks --locked pre-commit install --hook-type pre-push

# Initialize the database
uv run alembic upgrade head

# Start the backend (terminal 1)
# Note: --reload-dir is required to limit the watched directories; otherwise watchfiles scans
# node_modules / .venv / .git / .worktrees and hundreds of thousands of files, using over 50% of one CPU core
uv run uvicorn server.app:app --reload --reload-dir server --reload-dir lib --port 1241
# On native Windows, drop --reload: with reload enabled, uvicorn on Windows switches to an event loop
# that cannot create subprocesses, so the built-in Agent cannot launch Claude Code. Restart the backend manually after code changes
uv run uvicorn server.app:app --port 1241

# Start the frontend (terminal 2)
cd frontend && pnpm dev

# Open http://localhost:5173
```

When developing in parallel with separate git worktrees, new worktrees do not copy the `projects/` data directory. Automated tests use isolated temporary directories by default. If you need to manually debug a real project in a separate worktree, stop any backend instance writing to the original directory, copy an exclusive data directory clone, and point `ARCREEL_DATA_DIR` to that copy—do not let multiple instances share the main checkout's default data root, as sharing the SQLite database causes lock and startup migration conflicts.

### Documentation Site {#docs-site}

The documentation site in `website/` has its own `pnpm` lockfile. See `website/.node-version` for the Node.js version.

```bash
cd website
pnpm install --frozen-lockfile
pnpm start                 # Local preview
pnpm check                 # Type, format, translation sync, and site consistency checks
pnpm build                 # Build both locales and check links and anchors
```

Site search is available in the built site. Run `pnpm serve` after building to preview it.

## Testing {#testing}

Run `uv run python scripts/gate.py --changed` during development. Add `--full` before pushing to run the complete checks for each affected domain. Incremental backend quick checks share `.testmondata` seeds across worktrees by current `merge-base` in a shared cache directory (defaults to `~/.cache/arcreel/testmon-seeds/`, overridable via `ARCREEL_TESTMON_SEED_DIR`): a single-file snapshot is published atomically only after a cold-start full collection passes (retaining the 8 most recent baselines). New worktrees first try the current `merge-base` and then look for the nearest seed along its first-parent history, checking up to 64 commits including the `merge-base`. For domain and test selection, see "工具链与校验" (Toolchain and checks) in [`AGENTS.md`](https://github.com/ArcReel/ArcReel/blob/main/AGENTS.md) and [`docs/agents/testing.md`](https://github.com/ArcReel/ArcReel/blob/main/docs/agents/testing.md).

Pull requests and pushes to `main` run CI checks for the affected domains. Frontend or backend changes require `e2e-live` to pass. Skipping this job fails `ci-required`. Nightly runs the full live E2E suite and reports the results of deep checks. Weekly and release-candidate runs cover all domains, including container health and database compatibility. After changing shared configuration, run **Weekly and release verification** manually in GitHub Actions to check it before the next scheduled run.

### Frontend Live E2E Tests {#frontend-page-tests}

`frontend/e2e/live/` is a full-stack Playwright suite that starts an isolated backend with the built frontend to verify core cross-layer business flows. To run it locally:

```bash
cd frontend
pnpm exec playwright install chromium
pnpm e2e:live
```

The suite defaults to three parallel workers locally and two in CI. Each worker starts its own backend on an automatically assigned port. Set `E2E_WORKERS` to change the worker count. Setting only `E2E_PORT` selects one worker and fixes the port for the standard backend. Parallel workers and the auth backend always use automatically assigned ports.

For concurrent runs in the same checkout, give each suite its own output directory with `E2E_OUTPUT_DIR` (default `frontend/test-results`). Failed tests retain a trace. With `CI=1`, set `PLAYWRIGHT_HTML_OUTPUT_DIR` to choose the HTML report directory. For visual and interactive verification, start an isolated instance with `scripts/local_instance.py start` and attach screenshots or a screen recording to the pull request.

## Dependency Management {#dependency-management}

For the steps to add or upgrade a dependency, see [`docs/agents/dependencies.md`](https://github.com/ArcReel/ArcReel/blob/main/docs/agents/dependencies.md).

## Documentation Maintenance {#docs-maintenance}

The [documentation site](https://docs.arc-reel.com/en/) publishes the Chinese source from `website/docs/` and the English translations from `website/i18n/en/`. Local previews and builds copy the root `CONTRIBUTING.md` into the site. Update both locales in the same pull request when changing a published page, the README, this guide, or site UI copy. Follow the documentation maintenance instructions in [AGENTS.md](https://github.com/ArcReel/ArcReel/blob/main/AGENTS.md) to review and verify translations.

### Page Responsibilities {#page-responsibilities}

- **README** explains what ArcReel is for, shows publishable examples, and gives the shortest path to getting started.
- **User guides** explain how creators use ArcReel. The getting-started guide covers the first run, and topic guides cover full workflows and their limits.
- **Operations docs** cover deployment, upgrades, backup and recovery, and database migration.
- **Developer docs** help contributors set up a development environment, understand the architecture, and find extension points. The glossary and ADRs provide domain definitions and decision context.

### Writing Conventions {#writing-conventions}

Update the relevant documentation in the same pull request as the feature change. Write Markdown headings in published pages as `## Heading {#english-id}` with the same anchor in both locales.

Before publishing screenshots, videos, or examples, remove credentials, internal addresses, personal information, and private project content. Confirm that any novels, brands, music, and other materials are cleared for publication. Show real ArcReel output and identify the currency and example whenever you list costs.

## Workflow {#workflow}

### Branch Strategy (trunk-based) {#branching-strategy}

- `main` is the only long-lived branch. Complete all work on short-lived branches created from the latest `main`, then merge them back into `main` through a PR
- Never push directly to `main`. Personal branches are merged through the PR process as well; review the diff and acceptance checklist yourself before submitting

### Branch Naming Convention {#branch-naming}

Use `<type>/<slug>`, where `type` is one of the conventional commit types:

- `feat/` — New feature (for example, `feat/reference-video-backend`)
- `fix/` — Bug fix (for example, `fix/queue-lease-timeout`)
- `refactor/` — Refactoring (for example, `refactor/session-actor`)
- `docs/` — Documentation only (for example, `docs/contribution-infra`)
- `chore/` — Builds / tooling / version numbers / cleanup (for example, `chore/freeze-versions`)
- `ci/` — CI configuration (for example, `ci/testing-discipline`)
- `test/` — Tests only

Use lowercase words separated by hyphens for `slug`, briefly describing the branch's topic.

### Short Branch Lifetime {#short-lived-branches}

The time from creation to merge must be ≤ 3 days. If a branch runs longer, split it or rebase it onto the main line first; avoid submitting a long-lived branch directly for review.

### Squash Merge {#squash-merge}

Squash each PR into one commit when merging back into `main`, with a commit message that follows the conventional commits specification (see the next section). Choose "Squash and merge" on GitHub.

## Commit Conventions {#commit-convention}

Commit messages follow the [Conventional Commits](https://www.conventionalcommits.org/) format:

```
feat: 新增功能描述
fix: 修复问题描述
refactor: 重构描述
docs: 文档变更
chore: 构建/工具变更
```

The title format is `type(scope): 摘要`; scope is optional. With squash merging, the PR title becomes the changelog entry: describe the benefit users can perceive, use product terminology rather than implementation terminology (status_code, internal class names, and so on) for scope words, and qualify the scope accurately. For type values and changelog categories, see "Release Process" below and `.release-please-config.json`.

## Release Process {#release-process}

`main` is the development branch for 1.x. Submit urgent 0.x fixes to `release/0.40`, which was created from `v0.40.0`, and publish subsequent 0.x patch releases from that branch. Before publishing a 0.x patch release, backport the Docker release and public skill sync workflows and their shared `.github/scripts/is-latest-stable.sh` script to the maintenance branch so the release tag includes the version check.

Only the highest stable version tag in the repository can update the Docker `latest` tag. For example, once `v1.0.0` exists, publishing `v0.40.1` updates only `0.40.1`, `0.40`, and `0`.

The public skill mirror syncs automatically only when that highest stable version is published as a non-prerelease GitHub Release. Manual syncs bypass the version check. Confirm that you intend to overwrite the mirror with the skills from the selected tag, then replace `<tag>` with the published tag in the following command.

```bash
gh workflow run sync-public-skills.yml --ref <tag>
```

Version numbers and the changelog are maintained automatically by [release-please](https://github.com/googleapis/release-please) (configuration in `.release-please-config.json`, workflow in `.github/workflows/release-please.yml`). **Developers do not need to bump version numbers manually**—only write compliant conventional commits.

### Workflow {#release-workflow}

1. Squash-merge PRs into `main` according to the conventional commits specification
2. release-please scans commits since the previous release and automatically opens or updates a Release PR titled like `chore(main): release X.Y.Z`, containing the next version number and an updated `CHANGELOG.md`
3. Merging that Release PR automatically creates a `vX.Y.Z` tag and publishes a GitHub Release; `scripts/format_release_notes.py` maintains the desktop download table at the top of the release body and collapses long raw commit lists when highlights exist or entries exceed the threshold (`CHANGELOG.md` keeps the full archive)

### commit type → version increment {#commit-type-version-bump}

| commit type | Version increment | changelog |
|-------------|---------|-----------|
| `feat`      | minor   | ✨ 新功能 |
| `fix`       | patch   | 🐛 Bug 修复 |
| `feat!` / any type + `!` / footer containing `BREAKING CHANGE:` | **major** | ⚠️ BREAKING CHANGES (at the top of the changelog) |
| `chore` / `ci` / `build` / `test` / `style` / `refactor` / `docs` | No increment | Hidden |

`perf` and `revert` also appear in the changelog.

The `version` fields in `pyproject.toml` and `frontend/package.json` are maintained automatically by release-please (see the `# managed by release-please` comment in `pyproject.toml`) and are **read-only for developers**. On the Release PR branch, the workflow runs `uv lock --upgrade-package arcreel-catalog-data` to sync the application version and pin the factory catalog to the latest commit on the official catalog repository’s `main` branch. It validates the catalog files and checks that the built-in providers exactly match `PROVIDER_REGISTRY`. The workflow fails if the upgrade or validation fails and commits changes to `uv.lock` only after validation succeeds. The actual version state is defined by the git tag and `.release-please-manifest.json`.

This repository is configured for the standard SemVer (`1.0.0`) release track (both `bump-minor-pre-major` and `bump-patch-for-minor-pre-major` are set to `false` in `.release-please-config.json`). When cutting the `v1.0.0` release, do not add a persistent `release-as` key to `.release-please-config.json` (which would pin every subsequent release to `1.0.0`); instead, add a one-shot `Release-As: 1.0.0` commit footer to the actual `1.0.0` cutover commit.

### commit examples {#commit-examples}

```
# New feature (minor bump)
feat(image-backends): 支持 OpenAI DALL-E 3 后端

# Bug fix (patch bump)
fix(queue): 修复任务 lease 超时后未正确归还的问题

# With a scope and a body
feat(grid): 支持 grid_12 布局

将多宫格分镜系统扩展到 12 宫格，适用于长篇剧集的批量预览。
```

**This repository does not use breaking-change markers.** The frontend and backend are released together from one repository, and the backend API makes no versioned external guarantees—the bundled frontend evolves with each version, while external integrations use `/agent-installation-guide.md` to find the current installation entry point rather than depending on a version number. Classify API removals and changes normally as `fix`/`refactor`; do not add a `!` suffix or write a `BREAKING CHANGE:` footer. Correct an incorrectly marked merge according to its merge method: for an ordinary squash PR, edit the PR body to append a `BEGIN_COMMIT_OVERRIDE`/`END_COMMIT_OVERRIDE` block, then wait for the next main push or rerun the workflow manually; for an AFK rebase stage, after the final main push has updated the Release PR, update its version files, `CHANGELOG.md`, and the Release PR title and body (release-please parses the tag version and release notes from the PR title and body on merge), pass the integrity checks, and then merge the Release PR. Because `bump-minor-pre-major` is disabled in this repository, an accidental breaking-change marker directly triggers a major version bump and also requires correcting the changelog.

The following syntax is documented only to help identify incorrect markers. There are two equivalent ways to mark a **breaking change**:

```
# Form 1: append ! after the type
feat(api)!: 移除 /api/v1/legacy 端点

# Form 2: a footer containing BREAKING CHANGE (more common; allows a multi-line description)
feat(auth): 统一 API Key 验证逻辑

BREAKING CHANGE: /api/v1/api-keys 的返回结构改为 { items: [...] }，
旧客户端需要适配。
```

In both forms, release-please will:
- Bump the version number to major (with `bump-minor-pre-major` disabled, even an accidental marker during 0.x jumps directly to `1.0.0`)
- Insert a separate **⚠️ BREAKING CHANGES** section at the top of the changelog, summarizing the description of each breaking change
- Keep the commit's regular entry under the corresponding type section (such as `✨ 新功能`)
