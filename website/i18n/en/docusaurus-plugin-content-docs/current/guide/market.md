---
id: market
title: Market
sidebar_position: 6
---

# Market {#market}

Browse creative skills and endpoints from one or more market sources, install them locally, and follow upstream updates. This guide covers managing sources, reviewing entries, and installing or updating them. See [Providers and models](./providers.md#custom-providers) for endpoint setup and testing.

## 1. What Are the Market and Market Sources {#what-is-market}

- **Market**: the "Skill Market" section of global settings, with three tabs: "Browse", "My submissions", and "Settings". Browsing and installing run only on your local ArcReel and the market source repositories. They do not depend on any central service, and no account is required. Install counts and ratings come from an official service you can turn off; see [Install Counts, Ratings, and the Official Service](#official-service).
- **Market source**: a GitHub repository (or an equivalent `https://` direct link) whose root index file `arcreel-market.json` lists its market entries. The ArcReel backend fetches the index, endpoint definitions, and skill files on your behalf and only accesses raw file URLs.
- **Official market source**: [`ArcReel/arcreel-market`](https://github.com/ArcReel/arcreel-market) ships preconfigured. It can be disabled, renamed, and reordered, but not deleted. Every other source you add yourself is a third-party market source.
- **Market entry**: an installable item in an index, which can be a creative skill, a declarative endpoint, or a ComfyUI endpoint. An entry is uniquely identified by its slug within its market source. The same slug in different market sources does not mean the same definition; such entries are displayed side by side.

The market is a user feature: the embedded Agent does not browse or install market entries for you.

## 2. Manage Market Sources {#manage-sources}

Open the "Settings" tab in the "Skill Market" section; the "Market sources" list is where you manage sources. Each row shows the status, display name (the official source carries an "Official" badge), address, and last successful refresh time.

### 2.1 Add a Market Source {#add-source}

Enter any of the following forms in "Market source address" below the list, then click "Add":

| Form | Example |
|---|---|
| `owner/repo` | `ArcReel/arcreel-market` |
| `owner/repo@ref` (branch, tag, or commit) | `ArcReel/arcreel-market@main` |
| GitHub repository URL (optionally with `/tree/<ref>`) | `https://github.com/ArcReel/arcreel-market` |
| `https://` direct link ending in `arcreel-market.json` | `https://raw.githubusercontent.com/ArcReel/arcreel-market/main/arcreel-market.json` |

GitHub forms without a ref follow the repository's default branch. `http://` URLs, local paths, and `git@` addresses are not accepted, and a market source that is already registered cannot be added again.

Adding a source fetches its index immediately. If the fetch fails or the index is invalid, the source is rejected and the reason is shown. The display name defaults to the name in the index and can be renamed after adding.

A fixed third-party notice is shown below the add form:

> This market source is maintained by a third party and its content has not been reviewed by ArcReel. Make sure you trust the source before installing anything from it.

Endpoints determine where your API key goes. Skills can include scripts the agent runs. Only add sources you trust.

### 2.2 Enable, Disable, Reorder, Refresh, and Delete {#source-actions}

- **Enable toggle**: a disabled market source stays registered, but its entries are hidden. Endpoints and skills installed from it show "Unavailable in market" and keep working.
- **Reorder**: drag the handle at the start of a row, or focus the handle and press the up and down arrow keys. You can also choose "Move up" or "Move down" from the "More actions" menu at the end of the row.
- **Rename**: choose "Rename" from the "More actions" menu.
- **Refresh**: for a single source, choose "Refresh" from the "More actions" menu. "Refresh all" in the list header refreshes all enabled market sources in parallel.
- **Delete**: choose "Delete" from the "More actions" menu; it runs after confirmation. The official market source cannot be deleted; disable it instead if needed.
- **Homepage**: when the index provides a homepage, the "More actions" menu shows "Open homepage".

When you open the "Skill Market" section, enabled market sources last refreshed more than 1 hour ago are refreshed automatically in the background, while the page shows cached content first. If a refresh fails, the last successful snapshot is kept, and a banner above the grid lists each affected source's status, error, and snapshot time. Market source statuses are "OK", "Not refreshed yet", "Unreachable", "Invalid index", and "Requires a newer ArcReel".

### 2.3 GitHub Access Proxy {#github-proxy-prefix}

If the official market source fails to connect, select **Set up GitHub proxy** in the **Browse** banner to jump to the **Proxy prefix** field. Save your changes and refresh the source.

If your deployment cannot reach `raw.githubusercontent.com` directly, find "GitHub access proxy" on the "Settings" tab in the "Skill Market" section of global settings and enter a proxy prefix. When set, ArcReel prepends the prefix to every `raw.githubusercontent.com` address, covering index, definition, skill file, and icon fetches as well as the model catalog's official sync. Leave it empty to connect directly.

This is a single global setting, empty by default, and ArcReel does not preconfigure any proxy address. Once set, failed requests do not fall back to a direct connection. The proxy can see the requests passing through it, so only use a proxy you trust.

## 3. Browse and Install {#browse-and-install}

Under **Providers & Models → Custom endpoints**, select **Add a community endpoint** to browse endpoints directly.

### 3.1 Browse Entries {#browse-entries}

**Browse** opens on **Creative skills**. Switch to **Endpoints** to filter by image or video. Search by name, slug, author, or description. Select the hint to see matches in the other category. With the official service on, entries default to **Most popular** by install count. Choose **Highest rated** to see entries with at least three ratings first, or **Name** for alphabetical order. With the service off, entries appear alphabetically.

Each category shows the total across enabled sources. Select **Installed** to see only installed entries. Cards show whether a skill is installed globally or in a project. Open the skill and select files to review `SKILL.md`, references, and scripts. Once you trust the source, choose **Global** or a project under **Install skills in** in the dialog. Only project skills travel with project backups.

Check that the skill is enabled in the corresponding [skill list](./agent-engines.md#skill-scope). To try multiple cuts in a dialogue scene, install the skill in the current project and ask the Agent to apply it to a prompt preview only. The model must still support the required references and duration.

Select Endpoints to filter by media type. Open a card to review the endpoint definition, version, and source. Install or Update opens the confirmation dialog. Use Open Endpoint for an installed entry that is up to date.

If the card requires a newer ArcReel version, you can still view the details. Upgrade ArcReel before installing or updating the endpoint.

### 3.2 Confirm Installation {#confirm-install}

For a call endpoint, click its card or **Install** to open the confirmation dialog. Review the following details.

1. **Header**: name, author, version, market source, and homepage. For entries from a third-party market source, the dialog shows "This source has not been reviewed by ArcReel".
2. **Validation**: the definition's errors and warnings. "Confirm installation" is disabled, with the reason shown, when the index and definition do not match, validation reports errors, or the app version is lower than "Requires ArcReel ≥ x.y.z".
3. **Configuration hints**: the base URL and models suggested by the author. They are only suggestions, for reference when you later create a provider.
4. **Where credentials go**: the most important part to check before installing. Its content depends on the endpoint type.

   Declarative endpoints:

   - **Credentials sent to**: the original `submit.url` from the definition, the address your API key is sent to with the submit request;
   - **Polling URL**: the original `poll.url` from the definition;
   - **Authentication (original auth JSON)**: the original `auth` JSON from the definition, expanded by default, which describes how and where in the request your API key is sent.

   Confirm that these addresses belong to the provider or gateway you intend to use before continuing.

   ComfyUI endpoints:

   - The definition contains no request URL. Requests and credentials go to the ComfyUI server address you later enter in the provider;
   - **Authentication (original auth JSON)**: when the definition has an `auth` section, its original JSON is shown. This is usually for a ComfyUI server behind a reverse proxy. Without an `auth` section, the dialog shows "The definition has no auth section, so requests carry no credentials";
   - **Workflow summary**: the number of nodes in the workflow and how many times each node type (`class_type`) appears. When you submit a task after installation, ArcReel writes the prompt and other parameters into this workflow according to the node bindings, then submits it.

   Confirm that the node types match the custom nodes and models available on your ComfyUI server before continuing.

If an endpoint from the same author with the same name already exists locally, the dialog lists those endpoints for you to choose from:

- **Overwrite**: select an existing endpoint and overwrite it in place with the market definition. The endpoint key and attached models stay the same, and the endpoint follows this market entry from then on.
- **Create a copy**: create a new call endpoint; existing endpoints are unaffected.
- **Installed from X**: the endpoint already follows an entry from another market source. Its source is shown, but it cannot be selected for overwrite.
- If you decide not to install, click "Cancel" in the footer.

After you click "Confirm installation", the success message offers "Create provider with this endpoint" and "Open endpoint".

Only endpoints installed through the market count as "Installed". A definition imported from a local file is not bound to a market entry and does not count as installed, even if the author and name match.

## 4. Updates and Local Changes {#updates-and-local-changes}

Market version and local edits are tracked independently. A skill can show both an available update and local changes. Export a ZIP from the skill list or compare your edits before updating. Select the same destination in the market, review the new files and confirm the replacement. ArcReel backs up the old files in the trash first.

Endpoint status appears on market cards, in the installation dialog and in endpoint details.

| Market status | Meaning |
|---|---|
| Installed | The installed version matches the market source's current version |
| Update available | The version in the market source differs from the installed version (including when the author rolls the version back) |
| Unavailable in market | The market source is disabled or deleted, or the entry has been removed from the index; shown in endpoint details or the skills list. Local copies keep working |

"Locally modified" is a separate axis, independent of market status: it appears when the current definition differs from the installed definition. You can edit an installed endpoint directly, like any other custom call endpoint, and editing does not unbind it from the market entry.

The metadata row of an endpoint's detail header shows "From market <market source display name>". When the market source is disabled, "(market source disabled)" is appended. When it is deleted, the row shows the canonical form of the market source address instead, followed by "(market source deleted)".

### 4.1 Run an Update {#run-update}

When the status is "Update available", click "Update" on the market card or "Update" in the action row of the endpoint's detail to open the same confirmation dialog. Both declarative and ComfyUI endpoint details offer this entry point; endpoints not installed from the market show no market status badges, source information, or "Update".

- The header shows "Installed vX → Market vY". Validation, hints, and trust information are the same as during installation, so check where credentials are sent again before updating.
- When the endpoint carries the "Locally modified" badge, or its detail has unsaved changes, "Your local changes will be overwritten" appears above the primary button. Click "Export current definition first" to keep a copy.
- After you click "Update to vY", the market definition overwrites the local definition in place. The endpoint key and attached models stay the same, and newly submitted tasks use the new definition immediately.

An update discards your local changes to the endpoint. To keep your own version long term, export the current definition first, then import it with "Import" in the "Endpoints" section using "Import as a copy". Imported endpoints do not follow market entries.

## 5. Uninstall {#uninstall}

To uninstall a skill, open it in the corresponding global or project skill list, select **Uninstall** and confirm. ArcReel moves the old files to the trash. Another version with the same name may become active. Use the toggle to disable a skill temporarily.

There are two ways to uninstall a call endpoint.

- Click "Uninstall" in the footer of an installed entry's installation confirmation dialog, then click "Uninstall" again in the "Uninstall “name”?" confirmation.
- Click "Delete" in the endpoint detail of the "Endpoints" section; it runs after confirmation.

The endpoint and its installation record are deleted together. If models still use the endpoint, it cannot be deleted; the interface lists the models that reference it, so switch those models to another endpoint before uninstalling.

Disabling or deleting a market source does not uninstall installed endpoints.

## 6. Install Counts, Ratings, and the Official Service {#official-service}

The official service is an overlay run by the ArcReel team that records install counts and ratings for entries from the official market source. It takes no part in browsing or installing: when it is turned off or unreachable, the market works as usual and simply shows no numbers. The frontend only talks to your local server, which sends every request to the official service on its behalf.

### 6.1 Install Counts and Ratings {#installs-and-ratings}

- Cards of entries from the official market source show install counts and ratings next to the market source: the download icon marks the install count (a rounded display value from the official service), and the star marks the average rating and the number of ratings. Until there are enough ratings, only the number of ratings appears. Entries from third-party market sources show no numbers and are never sent to the official service.
- In the install confirmation dialog, you can rate an entry from 1 to 5 stars and change the rating anytime. Only installed entries can be rated. If this instance has yet to report the installation, ArcReel reports it before submitting your rating. You can rate a skill installed globally or in any project from global settings. Reopening the dialog shows the last rating submitted by this instance.

### 6.2 What Is Reported {#what-is-reported}

On the first installation of an official skill or endpoint, the local server reports the source, entry type, slug, entry version, and app version. The request header includes the instance ID. After a successful report, updates and installations in other projects send no further reports for that instance. Failed reports do not affect installation. Uninstalls and third-party installations send no reports.

The instance ID is a randomly generated UUID, created the first time it is needed and stored locally. It is not tied to your machine or any account, and the official service stores only its hash.

The first time you open the "Skill Market" section with the official service on, a notice at the top explains what is reported. Click "Got it", or click "Turn off official service" right away.

### 6.3 Turn Off the Official Service and Reset the Instance ID {#turn-off-official-service}

On the "Settings" tab of the "Skill Market" section, the "Official service" block provides:

- **Use the official service**: when turned off, the market page no longer shows install counts, ratings, or the notice, and the local server sends nothing to the official service.
- **Reset instance ID**: deletes the current instance ID; a new one is created the next time the official service is contacted. The official service then treats this ArcReel as a new instance, and earlier install reports and ratings are no longer linked to it. You can rate previously installed entries without reinstalling them.

For self-hosted deployments, set the environment variable `ARCREEL_OFFICIAL_SERVICE_URL` to empty to turn off the official service entirely; see [Deployment](../ops/deployment.md).

### 6.4 Share to the Official Market {#share-to-official-market}

Open a skill you created in global or project settings, save it and select **Share to Market**. Local checks cover files, frontmatter, icons and suspected credentials. Inspect each file and remove private materials, credentials and internal URLs. Automated checks may miss them. Confirm the display name, short description, and author credit. Optionally enter a GitHub username for a PR mention. The submission package uses `1.0.0` if the version is missing. Your local skill stays unchanged.

Select **Download submission ZIP** to download a package containing `skills/<slug>/`. Follow the [contribution instructions](#contribute-and-host) to submit it yourself. If the official service is on and accepts skills, you can also select **Submit official market PR** and open the public PR link in the dialog. Exporting a ZIP does not submit the skill.

Direct submissions allow up to 64 files and 3 MiB of uncompressed data in total. If the official service sets lower limits, the dialog shows those limits. For larger skills, download the submission ZIP and open a PR manually. The ZIP can contain up to 256 files and 32 MiB of uncompressed data in total.

When the official service is on, your own declarative and ComfyUI endpoints under "Endpoints" have a "Share to official market" button in the header. Save any unsaved changes first: the saved definition of the endpoint is what gets submitted.

1. The dialog first shows the local validation result, which follows the same rules as the official market's pre-check and CI. Any issues are listed one by one, and you cannot submit until all of them are fixed.
2. Fill in the **suggested slug**: the entry directory name, derived from the endpoint name by default, with lowercase letters, digits and hyphens only. Reviewers may adjust the final slug before merging.
3. Optionally enter your **GitHub username** to be @-mentioned in the PR, and attach a square icon (PNG, WebP or SVG, at most 64 KB).
4. After you click "Submit", the official service opens a PR on the official market source repository, and the review happens on GitHub: merged means accepted, closed means rejected.

Endpoint definitions contain no credentials; the `auth` section holds only placeholders. The submitted content appears publicly in the PR. Anything that looks like a secret written in directly blocks the submission: literal credentials in the `auth` section, literal values named `api_key`, `token`, `secret`, `Authorization`, `Cookie`, and similar at any depth of a ComfyUI workflow, or in the request headers, body, or URL query parameters of a declarative endpoint, and request header values that look like keys. Clear them before sharing. Submitting the same slug again while the PR is open pushes your changes to the same PR; submitting after the PR is merged or closed opens a new PR for review.

**Skill Market → My submissions** shows the status and PR links for skills and endpoints. Endpoint details show the latest submission. Deleting a local endpoint preserves its submission record. Opening the page refreshes the status. If the official service is unreachable, the last known status remains visible.

## 7. Contribute and Host Your Own Market Source {#contribute-and-host}

The official market source repository documentation is authoritative for the contribution workflow, content guidelines, and hosting your own market source:

- [Official market source README](https://github.com/ArcReel/arcreel-market/blob/main/README.en.md): browsing entries and hosting your own market source;
- [Official market source CONTRIBUTING](https://github.com/ArcReel/arcreel-market/blob/main/CONTRIBUTING.md): contribution workflow and content guidelines.

"Read the contribution guide" on the "My submissions" tab of the "Skill Market" section, and "Contribute to market" next to "Export" in endpoint details, also point to the CONTRIBUTING document above.
