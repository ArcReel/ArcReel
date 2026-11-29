---
id: asset-storage
title: Asset Libraries and Object Storage
sidebar_position: 5
---

# Asset Libraries and Object Storage {#object-storage-and-asset-library}

Object storage and provider asset libraries are configured in two separate sections under Settings: **Settings → Media storage** and **Settings → Provider asset library**. Both are optional. Projects use local files by default.

- To keep newly saved images in your own S3-compatible bucket (or provide external image URLs for provider asset library uploads and model [image URL input](./providers.md#model-settings)), configure a connection under **Settings → Media storage**; see [Configure Connections and Credentials](#configure-asset-storage) and [Save New Images to Object Storage](#remote-image-storage).
- To let a model reference images reviewed by the provider, set up an asset library account and bind its inference credential under **Settings → Provider asset library**. Then [upload an image](#upload-to-asset-library) or [select an existing asset](#select-from-asset-library).
- To move assets, check how the [global asset library](#asset-library-across-projects) and [project ZIPs](#asset-library-in-project-zip) handle image versions and links.

## Configure Connections and Credentials {#configure-asset-storage}

Volcano Engine Ark and BytePlus can keep reviewed materials in their provider asset libraries for use as `asset://` references during generation.

- **Object storage (Settings → Media storage)**: your own S3-compatible bucket connected over the standard S3 protocol. The configuration wizard includes 7 built-in provider presets — **Alibaba Cloud OSS**, **Tencent Cloud COS**, **Volcano Engine TOS**, **Cloudflare R2**, **Qiniu Kodo**, **AWS S3**, and **MinIO** — plus **Custom S3-compatible** for other services (such as Huawei Cloud OBS, Backblaze B2, or self-hosted S3 gateways). Selecting a preset prefills the endpoint template and default addressing style (**Auto**, **Virtual-hosted style**, or **Path style**); refer to the settings page guidance and each provider's official documentation for exact region IDs, endpoint formats, bucket naming rules, and credential types. Existing official Volcano Engine TOS and BytePlus connections are upgraded automatically to the matching `tos-s3-*` endpoint; custom TOS domains are preserved as-is and show a prompt to review the endpoint and run a connection test.
  - **Managed prefix exclusivity**: ArcReel manages objects under `arcreel-materials/` and `arcreel-relay/`. Dedicate these managed prefixes to a single ArcReel instance; do not share the same bucket and managed prefixes across multiple ArcReel instances, or automatic cleanup from one instance can delete images still used by another.
  - Saving the connection alone does not change where images are stored, and new images are still saved locally by default. To save new images to this bucket, also choose **Object storage** under **Save new images to**; see [Save New Images to Object Storage](#remote-image-storage).
  - **Staged connection test**: after saving, click **Test connection** to run 5 staged probes with per-step results: bucket probe (`HEAD Bucket`), writing a unique temporary probe object under the managed prefix (`PUT`), metadata check (`HEAD`), an unauthenticated presigned `GET` download with SHA-256 digest verification, and probe cleanup (`DELETE`, deleting only that probe and reporting any residual key if deletion fails). Passing confirms that the **ArcReel instance storage test passed**; whether external model or asset library providers can reach the endpoint from the public internet still depends on bucket policy and network reachability.
- **Instance public URL (Settings → Media storage, optional)**: empty by default, with zero configuration burden for local or LAN deployments. If you host ArcReel on the public internet without object storage, you can explicitly enter the full `http://` or `https://` base URL of this instance as a short-lived single-file relay fallback for external image fetches (covering provider asset library uploads and model image URL inputs).
  - **Priority and explicit failures**: when object storage is configured, presigned GET URLs from object storage are always preferred; object storage errors or convergence blocks fail explicitly and never silently fall back to the instance public URL.
  - **Independent single-file security boundary**: the public relay uses a dedicated read-only route (`/api/v1/external-image-relay/`) completely independent of login cookies, general access tokens, and `AUTH_ENABLED` (even with authentication disabled, every fetch strictly verifies the per-lease high-entropy random token digest bound to the lease ID, frozen content SHA-256 digest, purpose, and 24-hour expiration). Frozen copies are stored under the managed `external_image_relay/` directory in the data root, survive server restarts and full project deletions, and never accept project names or arbitrary paths. When no public URL is configured, the relay route refuses all requests; before changing or clearing a configured public URL, the settings UI warns that in-flight links will be affected.
  - **Basic reachability test**: **Test reachability** probes only the fixed verification path on the explicitly entered URL (redirects disabled, bounded timeout and response size, never derived from inbound `Host` headers). Passing confirms only an **instance self-check**; whether external model or asset-library providers can fetch from the public internet still depends on public routing, reverse proxy rules, and HTTPS certificates.
- **Asset library accounts (Settings → Provider asset library)**: the Access Key for the asset library control plane. It is stored separately from the inference API Key and needs asset library permissions. When adding an account, choose a site (Volcano Engine (China) or BytePlus (international)) and enter a project; the default project is `default`. The provider isolates assets by project, so the inference key must belong to the same project. Control-plane requests go only to the official address of the selected site, never to the inference key's Base URL. A provider asset belongs only to the cloud account that created it, so links and ingestion jobs record the cloud account that the account's Access Key ID belonged to at the time. After you replace the Access Key ID, existing links stay with the original cloud account and are no longer used for generation. Unfinished ingestion jobs do not proceed with the new Access Key. Upload or select the image again under the new account. Changing only the Secret Access Key does not affect existing links.
- **Inference key bindings (Settings → Provider asset library)**: for each Volcengine Ark key or custom provider, choose the asset library account it may use. After you change the inference key's secret or Base URL, or the account's site, project, or Access Key ID, the binding shows **Needs confirmation**, and that account's assets are not used until you confirm again. A binding only records that you confirmed the inference key and the account belong together; the provider still checks permissions on every call.

Access Keys are entered only on the settings page and are shown with only their first and last few characters when read back.

## Upload Images to an Asset Library {#upload-to-asset-library}

Choose **Upload to provider asset library** from the more-actions menu on a project asset card or on a derivative in the character details to upload the currently selected version of the image to each asset library account. Before uploading, configure either object storage (preferred) or, for public deployments without object storage, an **Instance public URL** under **Settings → Media storage**: ArcReel prefers issuing a 24-hour presigned download URL from your bucket (so local deployments using object storage do not need a public URL); when object storage is not configured and a public URL is set, ArcReel freezes a copy in its managed relay directory and issues a short-lived single-file relay link for ingestion.

- The provider reviews uploads asynchronously. The status moves through **Waiting to upload**, **Submitting**, and **Provider processing**, and ends as **Available** or **Failed**. Closing the window does not stop the upload, and only **Available** links are used for generation. On failure, the provider's error code and reason are shown.
- A link belongs to a specific version of the image. If you select another version during the upload, the result still belongs to the version that was submitted. The newly selected version must be uploaded separately; switching back to the old version uses its link again.
- If the result of the submission is unknown (for example, the network dropped), the status shows **Result unconfirmed**. ArcReel looks up the uploaded asset in the asset library from the submission record and does not create it again. If nothing turns up for a long time, unlink and upload again.
- **Unlink** only removes the link inside ArcReel. It deletes neither the ArcReel image nor the asset in the provider's library. Rename or delete provider assets in the provider console. You can upload again after unlinking.
- On the first upload, ArcReel creates an asset group named `ArcReel` in the account's project. The provider requires signing an authorization in its console before an asset group can be created; until then, uploads fail with the provider's error code.

Relay copies in the bucket all live under the `arcreel-relay/` prefix and are cleaned up automatically by ArcReel. Once an upload has a result, its copy is kept for at least 1 hour after it was written and then deleted; if there is never a result, the copy is kept until 1 hour after the download URL expires. Failed deletions are retried automatically, and cleanup never touches other objects in the bucket. When deleting the connection or changing the bucket or Endpoint, you can delete these copies immediately or leave them in the bucket. See [Save New Images to Object Storage](#remote-image-storage).

When an image is already [saved to object storage](#remote-image-storage), no relay copy is written; the download URL is signed for that image in the bucket directly. If you delete the image in ArcReel and purge it while the upload is still in progress, the image in the bucket is kept for the same period so the provider can still fetch it, and is deleted only after that period if nothing else uses it.

## Select an Existing Image from an Asset Library {#select-from-asset-library}

Choose **Select from provider asset library** from the more-actions menu on a project asset card or on a derivative in the character details to view the name, type, and availability of the assets in each account, and select an image that is already in the library to use as this asset image or derivative image. Selecting does not require object storage.

- Only image assets whose status is **Available** can be selected. ArcReel queries the asset from the provider, retrieves the original image from the access URL the provider returns, and saves it as a new version in the same way as an uploaded image: the new version appears in the version history, can be previewed and edited, and you can switch back to earlier versions.
- The new version is automatically linked to the selected asset with an **Available** link that records the asset library account's site, region, and project. Earlier versions do not inherit this link.
- If the original image cannot be retrieved, nothing is imported, for example when the asset was deleted on the provider side, the access URL has expired, or the network dropped. The original image must be PNG, JPEG, or WebP and no larger than 30 MB. When an import fails, the image keeps its previous version and no link is created; try again later or select another asset.
- Imports never compress or scale the original image, so the saved version matches the provider asset: asset images keep the original image bytes; derivative images are always saved as PNG, so a PNG original is saved as is and a JPEG or WebP original is converted to PNG with its original pixels.

## Save to the Global Asset Library and Apply to Other Projects {#asset-library-across-projects}

When **Add to Library** finds an entry of the same type and name, you can change the name before adding it or choose **Overwrite Existing** to update that entry. If a generation or edit task for the asset image or any of its derivatives is queued or running, wait for it to finish before adding the asset to the library. You can add a character while a voice preview is in progress.

When you save a project asset to the global asset library, or apply an asset from the global asset library to another project, the **Available** links of the current version of its asset image and derivative images go along with the images. They still belong to the original asset library account, site, region, and project.

- What goes along is a copy of each link, held independently by each project or by the global asset library: unlinking or replacing the image in one place does not affect the other copies.
- Generation still decides whether a link applies by the inference credential actually used for the call. If that credential is bound to a different account, the copied link does not apply and the image content is sent as usual.
- Only **Available** links are copied. Tasks that are still uploading or that failed are not copied; upload again in the target project if needed.
- After you delete the source project or asset, the global asset library and the projects it was applied to keep working, and the assets in the provider asset library are not deleted.

When you choose "Overwrite the project's asset of the same type", an asset with a queued or running task, including a character voice preview, stays as it is. Other idle assets in the batch can still be applied. Try overwriting again when the task finishes, or choose "Add with a new name".

## Project ZIPs and Provider Asset Links {#asset-library-in-project-zip}

When you export a project ZIP, the **Available** links of the image versions in the package go along with the images. They still belong to the original asset library account, site, region, and project. After you import the ZIP into another ArcReel instance, if the asset library account bound to the inference credential belongs to the same cloud account as the original account, generation uses these assets directly, without uploading again.

- An imported link is used only when the account bound to the inference credential belongs to the same cloud account as the original account and has the same site, region, and project. Otherwise the link is kept but not used, and the image content is sent as usual. Whether an asset can be used is ultimately decided by the provider for each account.
- Only **Available** links are included. Tasks that are still uploading, waiting for confirmation, or that failed are not included; upload again in the target project after import.
- A "current version only" ZIP includes links only for the versions that ship in the package. Images whose version records do not ship in the package (such as generated asset images) carry no links.
- The ZIP contains no asset library Access Keys, signed URLs, or object storage details. If an image in the package has been modified, its link is not imported, and the image is imported as usual.

## Use the Asset Library During Generation {#generate-with-asset-library}

Before a reference-to-video request is submitted, ArcReel determines the inference credential the video channel actually uses for this call, finds the asset library account that credential is bound to with a confirmed binding, and then checks, image by image, whether the currently selected version of each reference image has a link in that account. Links created by uploading and by importing follow the same rules.

- **The link is available**: the reference image is sent as an `asset://` asset reference, and the other reference images are sent as image content as usual. The number and order of reference images and the image numbering in the prompt stay the same.
- **No applicable link**: the image content is sent as usual. This applies when the inference credential has no binding or its binding needs to be confirmed again, when the current version has never been uploaded or imported, and when the model does not accept asset references.
- **The link is not yet available or ingestion failed**: when the link is in the **Waiting to upload**, **Submitting**, **Provider processing**, **Result unconfirmed**, or **Failed** state, ArcReel does not fall back to sending the image content and does not submit a request to the provider. The pre-submission check, the batch generation preview, and the cost estimate already report this problem and give no estimate for that unit. During execution, ArcReel checks again against the images actually sent; if the state changes after submission, generation fails during execution. The message names the image by its number: you can generate once ingestion is available; when ingestion failed, the message includes the provider's error code. You can also unlink and send the plain image instead.

Volcano Engine Ark and BytePlus accept asset references for reference images through the Seedance 2.0 and 2.5 call endpoints. ArcReel checks the selected endpoint for both built-in and custom providers. The model ID alone does not determine support, and the Seedance 1.x endpoint does not support asset references. First frames, end frames, storyboard images, and images sent for image generation still use the image content. After you switch inference credentials, ArcReel checks the new credential's binding and applies the links for that account.

When the provider rejects a request because an input image failed moderation (error codes that start with `InputImageSensitiveContentDetected`, for example `InputImageSensitiveContentDetected.PrivacyInformation`), ArcReel does not upload automatically, does not retry generation, and does not switch providers. The error shows the provider's error code and suggests uploading the related asset image to the provider asset library and generating again once ingestion is available. The error names the image only when the request contains a single reference image and no first or last frame; when the provider error does not identify the image, ArcReel does not guess. When the rejected image was already sent as an asset reference, the error instead suggests checking that asset in the provider console.

## Use the Asset Library in a Conversation {#asset-library-in-agent}

The ArcReel Agent and external Agents connected through remote MCP can perform the same asset library operations, using the same links as the asset cards:

- check the links and ingestion status of an image's current version, and the available asset library accounts;
- browse the existing assets in an asset library account, and save the image you choose as a new version of the asset image;
- upload a specific image to the asset library when you explicitly ask for it;
- unlink after you agree; neither the ArcReel image nor the provider asset is deleted.

The Agent uploads only when you explicitly ask. After a provider rejects a generation during moderation, the Agent relays the reason and explains that you can upload; you decide, and it does not upload or generate again automatically. After an upload, the Agent receives the ingestion job right away and does not wait for provider review; you can ask the Agent to check the status later. Object storage is still configured in the **Media storage** section, and asset library accounts and inference credential bindings are still configured in the **Provider asset library** section. The Agent cannot see their keys, and it cannot rename or delete assets in the provider asset library.

## Save New Images to Object Storage {#remote-image-storage}

By default, the object storage connection is only used to relay images for asset library uploads and model image URL inputs. To keep new images in the bucket and leave only a cache that can be cleaned up on this machine, choose **Object storage** under **Save new images to** in the **Settings → Media storage** section. This is a global setting for the instance. It defaults to **Local**, and there is no per-project or per-image option.

**Minimum setup**

1. Configure the object storage connection under **Settings → Media storage** and run **Test connection** to confirm that all staged probes (bucket check, write, metadata, presigned download, and cleanup) pass.
2. Under **Save new images to**, choose **Object storage**. The choice takes effect as soon as it is selected. It cannot be chosen while no connection is configured.

The connection's Access Key needs bucket-level list/probe permission (such as `s3:ListBucket` in AWS S3 IAM, required by the `HeadBucket` API) as well as object-level upload (`s3:PutObject`), read/metadata (`s3:GetObject`, which covers both `GetObject` and `HeadObject` APIs), and delete (`s3:DeleteObject`) permissions on this bucket. **Test connection** verifies these bucket probe, read, write, presigned download, and delete capabilities from the ArcReel instance. The delete permission is used to clean up relay copies and to remove image objects that are no longer used.

**What the setting affects**

- The setting applies only to images saved from now on: versioned images (generated and inpainted images, grid images and the storyboard images split from them, manually uploaded asset images, storyboard images, derivatives and grid images, and images selected from an asset library), unversioned project images (storyboard end frames, character original images, multi-format product original images, and the project's style reference image), imported project ZIPs, and images saved to the global asset library or applied to a project.
- Existing images and earlier versions are not moved and are still read from where they are. Switching back to an earlier version or restoring from the trash keeps that version's original location and does not count as saving a new image.
- Switching back to **Local** affects only images saved afterwards; images already in the bucket are still read as usual. A project can contain local and remote images at the same time.
- All newly saved project images follow this setting (scenes and props do not have original image fields). Video, audio, rendered outputs, project structure data, and databases are still always saved locally.

**Relay copies and image objects**

Each prefix in the bucket identifies a different kind of object with its own cleanup rules:

| Prefix | Content | Cleanup |
| --- | --- | --- |
| `arcreel-relay/` | Relay copies for asset library uploads and model image URL inputs | Deleted in the background once the task reaches a definite outcome or the download URL expires; see [Upload Images to an Asset Library](#upload-to-asset-library) |
| `arcreel-materials/` | Images saved to object storage, named by content, so identical images are stored once | Kept as long as version history, unversioned image locators, the trash, a deleted project, the global asset library, another project, or an external image lease still uses them; deleted by ArcReel once nothing uses them (for example, after permanently deleting from the trash or clearing an original/style reference image) |

Do not delete or overwrite objects under `arcreel-materials/` in the object storage console; otherwise the corresponding images can no longer be previewed, generated from, or exported. Relay cleanup never touches these objects. Dedicate `arcreel-materials/` and `arcreel-relay/` to a single ArcReel instance and do not share the same bucket and managed prefixes across multiple instances.

**Local cache**

Each remote image has a local cache copy that preview, generation, and image processing use directly. The cache is only a copy: after it is cleaned up, the image is fetched from object storage again when needed and its content is verified. Opening the workspace or viewing status does not trigger downloads.

- ArcReel cleans up cache files that have been idle for more than 24 hours once an hour in the background.
- To free space immediately, call `POST /api/v1/object-storage/work-cache/cleanup`. The request body can include `min_idle_seconds` to clean up only cache files idle for longer than that many seconds; the default is `0`. The response returns the number of files removed (`removed`), the bytes freed (`freed_bytes`), and the number of files kept because they are in use (`kept_in_use`).
- Cleanup only deletes cache files that are confirmed to be saved in object storage and match the remote content. Local images, files in use, and objects in the bucket are not affected.

**Backup and migration**

- The content of remote images lives only in the bucket, so a backup of the ArcReel data directory does not include it; meanwhile, video, audio, project structure data, and databases remain on local disk. A complete backup must therefore include both the ArcReel data directory and the objects under `arcreel-materials/` in the bucket (or enable versioning on the bucket). See [Backup and Restore](../ops/deployment.md#backup-and-restore).
- To move to another ArcReel instance, export a project ZIP. Before exporting, ArcReel fetches remote images whose cache has been cleaned up (including versioned images as well as storyboard end frames, character/product original images, and style reference images), so the ZIP contains the actual image content and no bucket name or access keys. The other instance saves these images again according to its own **Save new images to** setting.

**Changing or deleting the connection**

- ArcReel keeps a single active object storage connection and does not maintain a list of read-only retired connections.
- **When no formal objects are in use in the old bucket**: the lightweight confirmation dialog applies. **Also delete files ArcReel wrote to the bucket that are awaiting deletion** is selected by default, and the connection is replaced or deleted directly. If **Save new images to** was **Local**, it stays **Local** after switching buckets; deleting the connection always switches it back to **Local**.
- **When formal objects are in use in the old bucket** (across active project version histories, project trash, deleted projects, and the global asset library): changing the bucket, Endpoint, or region, or deleting the connection opens an impact summary dialog showing in-use object counts, how many objects must be downloaded with estimated download size, and affected pending ingestion leases, then runs an idempotent, resumable **converge to local** workflow:
  - While converging, new remote writes and new presigned URLs on the old connection are paused (normal reads and same-bucket Access Key rotation remain available), and newly localized files are protected from cache cleanup.
  - Before confirming, you can select **Keep files in the old bucket (no remote DELETE)**. When enabled, neither convergence nor immediate/background cleanup sends any `DELETE` requests to the old bucket.
  - ArcReel first reuses valid local copies matching the SHA-256 digest across all holders, then downloads remaining objects from the old bucket and verifies SHA-256 before writing locally. If a current local file was modified externally, ArcReel preserves the conflict file without overwriting it. Network drops, disk-full errors, or restarts leave the old connection and already localized files intact so you can resume or cancel convergence afterwards.
  - Once all references are localized with zero remaining holds, ArcReel disposes or keeps old-bucket records according to your choice and atomically switches to the new connection (preserving **Save new images to**) or deletes the old connection (switching **Save new images to** back to **Local**).
- **Force disconnect when the old bucket is permanently unreachable**: if normal convergence fails because the cloud account was closed, the bucket was deleted, or credentials were revoked, use **Bucket unreachable? Force disconnect** to open an explicit second confirmation. The dialog lists every item lacking a valid local copy (with a copy button). When confirmed, ArcReel first salvages every remaining valid local work file matching SHA-256 across active projects, trash, deleted projects, and the global asset library into permanent local files, then removes the old connection and sets **Save new images to** back to **Local**.
- Updating only the Access Key or addressing style for the same Endpoint and bucket applies in place without triggering convergence. Changing the bucket or Endpoint requires explicitly entering credentials for the new target.
- If an image save collides with switching or starting convergence, that save fails and keeps the previous image; retry after convergence completes. While a project is being deleted or replaced by an import, images saved to that project fail and existing images are unaffected.
- If any deletions fail when cleanup is selected, ArcReel reports the count and reason once, completes the connection change, and clears its records; clean up remaining files in the original bucket console. Other objects in the bucket are unaffected. Affected pending ingestion jobs fail after leaving the old bucket; original images remain in ArcReel and can be uploaded again after unlinking.

**Troubleshooting**

- **"The image could not be saved to object storage"**: the new version does not appear, and earlier versions, artifacts, and files are unchanged. Use **Test connection** to check the connection, check the Access Key's upload permission and the network, and try again. You can also switch back to **Local** and keep working. If this message appears while importing a project ZIP, the import did not write any project; check the connection and import again.
- **The region, Endpoint, or bucket is wrong and images keep failing to save**: first switch **Save new images to** back to **Local**, then edit the connection to correct it, or delete the connection and configure it again. When the connection has no formal objects in use (only failed save attempts), you can edit or delete it directly with the cleanup option described above: if the original Endpoint is unreachable, ArcReel reports the network failure once and clears the records, and any objects already written to the original bucket that could not be deleted can be cleaned up in the object storage console. When the old bucket still has formal objects in use, editing or deleting enters the convergence workflow—if the old Endpoint is unreachable, convergence stops and keeps the old connection intact so you can restore access and retry; only if the old bucket is permanently unreachable should you review the unrecoverable list and separately confirm force disconnect. Do not bulk-delete objects by the `arcreel-materials/` prefix: if the bucket is the same before and after the correction, it contains images that are in use.
- **"The image could not be retrieved from object storage" during preview, generation, or export**: check the network and read permissions first. The project trash only keeps a reference to the image in the storage bucket. If the object was deleted or overwritten, restore the original contents to the same object key from a bucket backup or an earlier bucket version, then retry. If you cannot recover the original contents, use an image version you can still access, or generate or upload the image again.
- **The image is saved in the original bucket, but the current connection was deleted or points to another bucket**: the connection's bucket or Endpoint no longer matches the settings used when the image was saved. Change the connection back to the original bucket and Endpoint to read it again.
- **New images are set to be saved to object storage, but no connection is configured**: configure the connection, or switch **Save new images to** back to **Local**.
- **Saving images is slow**: images are uploaded to object storage while the version is saved, and the new version appears only after the upload is confirmed. During the upload, other image saves in the same project wait in line; this is more noticeable with large images or slow networks. When importing a project ZIP, images are uploaded one by one within the import request.
