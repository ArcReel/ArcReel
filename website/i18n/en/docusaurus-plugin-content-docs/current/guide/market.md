---
id: market
title: Market
description: Add market sources, browse, install, update, and share creative skills and custom endpoints.
sidebar_position: 9
---

# Market {#market}

Open **Market** in global settings to browse and install creative skills, declarative endpoints, and ComfyUI endpoints from one or more market sources, and pull upstream updates when available. For endpoint configuration and testing, see [Providers and models](./providers.md#custom-providers).

## Market and market sources {#what-is-market}

- **Market** has three tabs (**Browse**, **My submissions**, and **Settings**). Browsing and installing run directly between your local ArcReel server and source repositories, with no account or central server required.
- **Market source** is a GitHub repository or direct `https://` URL pointing to an `arcreel-market.json` index. The ArcReel backend fetches indexes, endpoint definitions, and skill files for you.
- **Official source** [`ArcReel/arcreel-market`](https://github.com/ArcReel/arcreel-market) ships preinstalled. You can disable, rename, and reorder it, but not delete it. Any other source you add is a third-party source.
- **Market entry** is uniquely identified by its slug within a source. Entries with the same slug in different sources appear side by side.

Market actions are UI-only. The embedded Agent does not browse or install market entries for you.

## Manage market sources {#manage-sources}

Open **Settings → Market → Settings** to manage your **Market sources** list. Each row shows status, display name, URL, and last successful refresh time.

### Add a market source {#add-source}

Enter any of these formats under **Market source URL** and click **Add**.

| Format | Example |
| --- | --- |
| `owner/repo` | `ArcReel/arcreel-market` |
| `owner/repo@ref` (branch, tag, or commit) | `ArcReel/arcreel-market@main` |
| GitHub repository URL (optional `/tree/<ref>`) | `https://github.com/ArcReel/arcreel-market` |
| Direct `https://` URL ending in `arcreel-market.json` | `https://raw.githubusercontent.com/ArcReel/arcreel-market/main/arcreel-market.json` |

`http://`, local paths, `git@` URLs, and duplicate sources are rejected. ArcReel validates the index immediately on add and reports any error. Third-party sources are not reviewed by ArcReel. Endpoints control where API keys are sent, and skills can include executable scripts, so add only sources you trust.

### Enable, reorder, refresh, and delete {#source-actions}

- **Enable toggle.** Disabling hides the source's entries while keeping installed copies working and labeled **Unavailable in market**.
- **Reorder and rename.** Drag the row handle or use the row menu to move up, move down, or **Rename**.
- **Refresh.** Refresh one source from its menu, or click **Refresh all** to refresh all enabled sources in parallel. Opening Market automatically refreshes enabled sources in the background if more than 1 hour has passed since the last successful refresh. On failure, ArcReel keeps the last good snapshot and shows errors in a banner.
- **Delete and homepage.** Delete third-party sources from the row menu, or open the source's homepage when provided.

### GitHub proxy prefix {#github-proxy-prefix}

If your deployment cannot reach GitHub directly, set **Proxy prefix** under **GitHub access proxy** in **Settings → Market → Settings** (or click **Set GitHub proxy** in the error prompt when the official source fails).

When set, ArcReel prepends the prefix to three classes of GitHub requests.

- All `raw.githubusercontent.com` requests, covering market indexes, endpoint definitions, skill files, entry icons, and official model catalog sync (these requests do not fall back to direct connections on failure).
- `api.github.com` requests for Harness update checks (Pi primary source and Codex GitHub fallback, falling back to direct GitHub on failure).
- Managed **Pi** CLI release archive downloads from GitHub Releases (falling back to direct GitHub on failure; `SHA256SUMS` always fetches directly from `github.com`, see [Restricted networks and proxy setup](./agent-engines.md#cli-install-network)).

This setting is a single global value left empty by default. The proxy sees traffic passing through it, so use only a proxy you trust.

## Browse and install {#browse-and-install}

Click **Add endpoint from community** in **Settings → Providers & Models → Custom Endpoints** to jump straight to endpoints in the market.

### Browse entries {#browse-entries}

**Browse** opens on **Creative skills**. Switch to endpoints to filter by image or video, search by name, slug, author, or summary, and click **Installed** to view only installed entries. When the official service is enabled, entries sort by installs by default, with options for rating (requiring at least 3 ratings to rank first) or name. When disabled, entries sort by name.

Before installing a skill, inspect `SKILL.md`, reference files, and scripts by clicking each file path, then install globally or into the current project (only project skills travel in project backups). Verify enabled state in [Creative skills](./agent-engines.md#skills). Entries marked **Requires ArcReel ≥ x.y.z** can be inspected, but require upgrading ArcReel before installing or updating.

### Confirm endpoint installation {#confirm-install}

Clicking an endpoint card or **Install** opens the confirmation dialog. Review all four sections before confirming.

1. **Header and source.** Check name, author, version, and source. Third-party entries display an unverified warning.
2. **Validation.** Index mismatches, validation errors, or an older ArcReel version disable **Confirm install**.
3. **Suggested setup.** Author-suggested base URLs and models are hints for provider setup.
4. **Credential destination.** Declarative endpoints display the raw `submit.url`, `poll.url`, and `auth` JSON so you can verify where your API key goes. ComfyUI endpoints send requests to your own ComfyUI URL and show the `auth` JSON plus a summary of workflow node types so you can confirm compatibility with your ComfyUI server.

If a local endpoint already shares the same author and name, choose **Overwrite** (keeping the endpoint key and attached models while tracking the market entry) or **Create copy**. Endpoints already tracking another market source cannot be overwritten. Endpoints imported from local files do not bind to market entries and are not marked **Installed**.

## Updates, local changes, and uninstall {#updates-and-uninstall}

Market status and **Locally modified** are tracked independently. You can edit installed endpoints directly without unlinking them from their market entry.

| Market status | Meaning |
| --- | --- |
| Installed | Local installed version matches the market source |
| Update available | Market source version differs from the installed version (including rollbacks) |
| Unavailable in market | Source is disabled or deleted, or the entry was removed from the index; the local copy still works |

### Run an update {#run-update}

- **Update a skill.** If marked **Locally modified**, export a ZIP backup from the skills list first, then reinstall to the same scope from the market. Replaced files move to trash.
- **Update an endpoint.** Click **Update** on the market card or endpoint detail page, review validation and credential targets again, and click **Export current definition first** if you have local edits. Updating overwrites the local definition in place while keeping attached models intact. To maintain a custom fork long-term, export and re-import it as a copy under **Custom Endpoints**.

### Uninstall {#uninstall}

- **Uninstall a skill.** Open it in the global or project skills list and click **Uninstall**. Files move to trash. To pause it temporarily, disable its toggle instead.
- **Uninstall an endpoint.** Click **Uninstall** in the market dialog, or click **Delete** on the endpoint detail page in **Settings → Providers & Models → Custom Endpoints**. Reassign any models referencing the endpoint before deleting it. Disabling or deleting a market source never uninstalls local entries.

## Official service, telemetry, and submissions {#official-service}

The official service provides install counts, 1-to-5-star ratings, and sharing submissions for official market entries. It is not required for browsing or installation, and all requests are proxied through your local server.

- **Market events and default telemetry.** On the first install of an official market entry, your server sends the source, entry type, slug, entry version, and app version with a locally generated random UUIDv4 instance ID (the service stores only its hash). Updates, installs into extra projects, uninstalls, and third-party entries are not reported, and reading install counts or ratings does not send the instance ID. Default deployments also send anonymous usage telemetry (with the instance ID), which can be disabled via `ARCREEL_TELEMETRY_ENABLED=false` or `DO_NOT_TRACK=1`.
- **Disable official service and telemetry.** Set `ARCREEL_OFFICIAL_SERVICE_URL` to an empty string and restart ArcReel to stop official service requests and disable telemetry at the same time. See [Environment variables](../ops/deployment.md#env-vars). Browsing, installing, and exporting submission ZIPs continue working normally.

### Share to the official market {#share-to-official-market}

- **Share a skill.** Open your saved skill in the global or project skills list and click **Share to market**. Local checks scan files, frontmatter, icon, and suspected plaintext credentials. After reviewing public files, click **Download submission ZIP** to open a manual PR, or **Submit official market PR** when the official service is enabled.
- **Share an endpoint.** Open your saved declarative or ComfyUI endpoint in **Settings → Providers & Models → Custom Endpoints** and click **Share to official market**. Enter a suggested slug, optional GitHub username, and optional icon. Submission is blocked if suspected plaintext keys, tokens, or cookies are detected.

Track submission status and public PR links under **Market → My submissions**. For contribution rules and hosting your own source, see the [arcreel-market README](https://github.com/ArcReel/arcreel-market#readme) and [CONTRIBUTING](https://github.com/ArcReel/arcreel-market/blob/main/CONTRIBUTING.md).

## Limits at a glance {#limits}

| Item | Limit |
| --- | --- |
| Direct skill PR submission | Up to `64` files and `3 MiB` uncompressed total |
| Exported skill submission ZIP | Up to `256` files and `32 MiB` uncompressed total (`SKILL.md` max `512 KiB`) |
| Entry icon | Square PNG, WebP, or SVG, up to `64 KB` |
| Source auto-refresh interval | Background refresh after `1` hour since last successful refresh |
| Rating sort threshold | Minimum `3` ratings to rank by average rating |
