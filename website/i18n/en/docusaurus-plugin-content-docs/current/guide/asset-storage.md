---
id: asset-storage
title: Provider asset library
description: Configure Volcengine Ark and BytePlus asset library accounts to upload and reuse approved reference images.
sidebar_position: 10
---

# Provider asset library {#asset-storage}

Volcengine Ark and BytePlus offer a provider asset library where you can pre-submit reference images for provider review and pass them as `asset://` references during reference-to-video generation. This setup is optional. By default, ArcReel sends local image files directly.

To configure S3-compatible object storage, persist new images in a bucket, manage local cache, or troubleshoot object storage, see [Object storage and media storage](../ops/object-storage.md).

## Prerequisites {#prerequisites}

- **Uploading images to a provider asset library** requires an external image delivery channel under **Settings → Storage & Trash → Media storage**. Configure S3-compatible object storage (recommended), or set a public instance URL for a publicly reachable deployment. See [Object storage and media storage](../ops/object-storage.md).
- **Selecting existing images from a provider asset library** does not require object storage or a public URL.
- Prepare an Access Key with provider asset library permissions. ArcReel stores it separately from your inference API Key.

## Configure accounts and bindings {#configure-accounts}

Open **Settings → Providers & Models → Asset Library Accounts** to register accounts and bind them to inference credentials.

1. Add an asset library account. Select the site (Volcengine China or BytePlus Global), enter the project name (`default` by default), and enter the Access Key. Control-plane requests always go to the selected site's official endpoint, not your custom inference base URL.
2. Bind each Volcengine Ark key or custom provider that uses the library to the matching account. The inference credential and asset library account must belong to the same cloud account and project.

Saved Access Keys display only the first and last few characters. Keep these rules in mind when editing credentials.

- Updating only the Secret Access Key keeps existing asset links intact.
- Changing the Access Key ID to a different key leaves old links under the previous cloud account. New generations stop using old links, and pending upload jobs do not switch to the new key. Upload or select images again under the new account.
- Changing an inference credential's key or base URL, or changing an account's site, project, or Access Key ID, marks the binding as **Reconfirmation required**. ArcReel ignores that account's links until you confirm the binding again.

## Upload and select assets {#upload-and-select}

### Upload images to the asset library {#upload-to-asset-library}

Open the actions menu on an asset, character look, or scene variant and select **Upload to provider asset library** to submit the currently selected image version for each account.

- On the first upload, ArcReel creates an asset group named `ArcReel` inside the chosen project. If your provider requires signing an authorization before creating groups, complete that step in the provider console first.
- Provider review runs asynchronously through **Queued**, **Submitting**, and **Processing**, ending in **Available** or **Failed**. Closing the dialog does not interrupt the job.
- Links belong to a specific image version. Switching versions during upload does not move the link. Upload the new version separately, or switch back to reuse the older link.
- Selecting **Unlink** removes only the record in ArcReel. It does not delete the local image or the asset in the provider console. Rename or delete remote assets in the provider console.

### Select existing images from the asset library {#select-from-asset-library}

Open the actions menu on an asset, character look, or scene variant and select **Select from provider asset library** to browse and import **Available** images from an account.

- ArcReel fetches the original image, saves it as a new version on the asset, character look, or scene variant, and links that new version as **Available**. Earlier versions do not inherit the link.
- Source images must be PNG, JPEG, or WebP and no larger than 30 MB. ArcReel does not compress or resize imported images.

## Cross-project reuse and backups {#reuse-and-backups}

Adding a project asset to the **Asset Library**, applying it to another project, or exporting a project ZIP carries independent copies of **Available** links on the included versions. Pending, unconfirmed, or failed upload records are not copied.

- Unlinking, replacing an image, or deleting the source project does not affect other copies or the remote provider asset.
- Project ZIP archives never include Access Keys, presigned URLs, or object storage settings. If an image file inside the ZIP is modified externally, its link is skipped on import.
- After import or reuse, ArcReel uses the `asset://` reference only when the active inference credential is bound to an account matching the original cloud account, site, region, and project.

## Use during generation and in Agent chat {#generation-and-agent}

Before submitting reference-to-video generation, ArcReel resolves the active inference credential, checks its confirmed asset library binding, and inspects each reference image's current version.

- **Scope.** Only reference images sent through **Volcengine Ark (Seedance 2.0)** and **Volcengine Ark (Seedance 2.5)** endpoints use `asset://` references. Seedance 1.x, start frames, end frames, storyboard images, and image generation still send image content directly.
- **Available link.** ArcReel sends that reference image as `asset://`, while unlinked reference images send image content as usual without changing order or numbering.
- **No applicable link.** If the credential is unbound, pending reconfirmation, or the current version has no link, ArcReel sends image content directly.
- **Pending or failed link.** If a link is queued, submitting, processing, awaiting confirmation, or failed, ArcReel blocks submission before sending and identifies the affected image instead of silently falling back. Wait until it becomes available, or unlink it to send the image directly.

Both the embedded ArcReel Agent and external `/mcp` Agents can check link status, browse and import existing assets, start uploads, and unlink records. Status checks are read-only, while upload, import, and unlink require edit permission. Configure accounts and storage in **Settings → Providers & Models → Asset Library Accounts** and **Settings → Storage & Trash → Media storage**. Agents cannot read keys or rename or delete remote assets.

## Troubleshooting {#troubleshooting}

| Symptom | Cause and action |
| --- | --- |
| First upload fails with a missing group authorization error | Sign the asset group authorization in the Volcengine or BytePlus console, then retry the upload. |
| Upload stays in **Awaiting confirmation** | Network dropped during submission and ArcReel is checking the provider record. If it does not settle, unlink and upload again. |
| Reference-to-video submission is blocked on a named image | That image's upload is still pending or failed. Wait for **Available**, or unlink it to send the image directly. |
| Binding shows **Reconfirmation required** | The inference credential or asset library account changed. Review and reconfirm the binding in **Settings → Providers & Models → Asset Library Accounts**. |
| Provider returns `InputImageSensitiveContentDetected` | The image failed provider moderation and ArcReel does not retry automatically. Check the asset in the provider console or replace the image; if sent as a plain image, upload it to the asset library first. |
| Import from the asset library fails | Confirm the remote asset still exists, the URL has not expired, and the image is a PNG, JPEG, or WebP file under 30 MB, then retry. |
