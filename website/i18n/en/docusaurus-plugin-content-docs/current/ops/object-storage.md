---
id: object-storage
title: Object storage
description: Configure S3-compatible object storage for new ArcReel images, manage local work cache, and plan backups and connection changes.
sidebar_position: 4
---

# Object storage {#object-storage}

This guide is for administrators configuring S3-compatible object storage for persistent new images and external relay copies. For creator-side asset library bindings and uploads, see [Asset library and object storage](../guide/asset-storage.md).

## Supported presets {#supported-presets}

ArcReel connects through the standard S3 API and ships with seven provider presets plus a custom fallback under **Settings → Storage & Trash → Media storage**:

| Preset | Default addressing | Endpoint and bucket notes |
| --- | --- | --- |
| Alibaba Cloud OSS | Virtual-hosted | Region is the region ID (such as `cn-hangzhou`, without `oss-`); endpoint is `https://oss-<region>.aliyuncs.com` |
| Tencent Cloud COS | Virtual-hosted | Bucket name must include the APPID suffix (such as `my-bucket-1250000000`); region is the short code (such as `ap-guangzhou`) |
| Volcengine TOS | Virtual-hosted | Use the `tos-s3-` S3-compatible endpoint (such as `https://tos-s3-cn-beijing.volces.com`) |
| Cloudflare R2 | Auto | Set region to `auto`, insert your account ID in the endpoint, and use an R2 S3 API token |
| Qiniu Kodo | Auto | Set region to the S3 region ID (such as `cn-east-1`); endpoint is `https://s3.<region>.qiniucs.com` |
| AWS S3 | Auto | Set region to the AWS Region; endpoint is `https://s3.<region>.amazonaws.com` (`.com.cn` in China regions) |
| MinIO | Path-style | Endpoint must be the S3 API port (not the web console); region is usually `us-east-1` or `MINIO_SITE_REGION` |
| Custom S3-compatible | Auto | Works for Huawei OBS, Backblaze B2, and self-hosted S3 gateways; switch to path-style if bucket DNS or TLS fails |

## Permissions and setup {#configure-and-verify}

### Required permissions {#required-permissions}

Grant the Access Key these bucket and object permissions:

- Bucket check and listing (for example `s3:ListBucket` in AWS IAM)
- Object upload (`s3:PutObject`)
- Object read and metadata (`s3:GetObject`)
- Object delete (`s3:DeleteObject`, required for probe cleanup, relay expiry, and reclaiming unreferenced images)

### Configure and verify {#setup-steps}

1. Open **Settings → Storage & Trash → Media storage**, pick a preset, and enter your region, endpoint, bucket name, and Access Key.
2. Save and select **Test connection**. ArcReel verifies bucket access, temporary object write, metadata read, presigned download, and probe deletion. A passing check confirms storage access from the ArcReel server.
3. To persist newly saved images in the bucket instead of using the bucket only for temporary relay, set **New image storage** to **Object storage**. This instance-wide setting takes effect immediately for future image saves.

**Managed prefixes and scope:**

- ArcReel manages two prefixes inside the bucket: `arcreel-materials/` for persistent images and `arcreel-relay/` for temporary transfer copies. Dedicate these prefixes to a single ArcReel instance. Never share them across multiple instances, and never manually delete or overwrite objects under `arcreel-materials/`.
- Switching to **Object storage** applies only to images saved afterward; existing local images stay in place. Switching back to **Local** leaves existing bucket images readable. Videos, audio, rendered exports, project metadata, and the database always stay local.

## Local work cache and cleanup {#work-cache}

Remote images keep a local working cache for previews, generation, and image processing. If a cached file is removed, ArcReel fetches it again from the bucket on demand.

- **Automatic cleanup.** A background task runs every hour and removes remote cache files idle for more than 24 hours once their remote copy is confirmed. Local images, files in active use, and bucket objects are untouched.
- **Manual space reclamation.** There is no separate UI button for cache eviction. With authentication enabled (the default), obtain a token from `POST /api/v1/auth/login` (or reuse an active login token) and call the maintenance endpoint with `Authorization: Bearer`:

  ```bash
  curl -X POST http://127.0.0.1:1241/api/v1/object-storage/work-cache/cleanup \
    -H "Authorization: Bearer <TOKEN>" \
    -H "Content-Type: application/json" \
    -d '{"min_idle_seconds": 0}'
  ```

  `min_idle_seconds` defaults to `0` (evict all idle remote cache files). The response returns `removed`, `freed_bytes`, and `kept_in_use`.

## Backups and trash {#backup-and-trash}

- **Local backups do not include bucket images.** Data-root backups hold the database, project metadata, local video and audio, and evictable cache files, not the authoritative images in your bucket. For point-in-time recovery, back up `arcreel-materials/` while writes are stopped or enable bucket versioning. See [Backup and upgrade](./backup-and-upgrade.md).
- **Trash stores references only.** Project trash and deleted projects keep object references rather than copying bucket bytes. See [Files and trash](../guide/files-and-trash.md). Objects stay in the bucket while any active project, global asset, or trash entry references them, and are reclaimed automatically after permanent deletion leaves zero references.
- **Project ZIP export.** Exporting a project ZIP pulls down any evicted remote images before packing. The archive contains image files and never includes bucket names or credentials.

## Changing or removing a connection {#change-or-remove-connection}

ArcReel maintains one active object-storage connection at a time. Rotating Access Keys or changing addressing style for the same bucket applies in place. When switching buckets, changing endpoints, or deleting the connection:

- **No active remote images in the old bucket.** Confirm the dialog to switch or delete immediately, with an option to clean up leftover temporary files.
- **Active remote images still live in the old bucket.** ArcReel starts a resumable relocation flow that downloads active images into permanent local files before switching to the new connection or reverting to **Local**. Check **Keep files in old bucket** before confirming if you want ArcReel to skip deleting objects from the old bucket.
- **Old bucket is permanently unreachable.** If the bucket or cloud account was deleted and relocation cannot finish, select **Old bucket unreachable? Force disconnect**. ArcReel lists unrecoverable items, salvages any valid local cache copies into permanent local files, removes the connection, and resets **New image storage** to **Local**.

## Troubleshooting {#troubleshooting}

| Symptom | Likely cause | Action |
| --- | --- | --- |
| Saving an image or importing a ZIP fails to write to object storage | Missing upload permission, network timeout, or wrong endpoint | Run **Test connection** to check permissions and reachability, or switch **New image storage** back to **Local** temporarily |
| Wrong region, endpoint, or bucket causes repeated failures | Misconfigured connection with no valid remote images yet | Switch back to **Local**, edit or delete the connection, and test again; never wipe `arcreel-materials/` on a bucket with live data |
| Preview, generation, or export cannot fetch an image | Network outage, missing read permission, or object deleted/modified in the bucket | Check network and read permissions; if the object was removed, restore it from bucket versioning or backup at the same key, or pick another image version |
| Error says the image belongs to a previous bucket | Active connection points to a different bucket or was deleted | Reconnect to the original bucket and endpoint to read the image, then relocate cleanly |
| Error says object storage is enabled without a connection | Storage target is set to **Object storage** with no configured connection | Configure and test a connection, or switch **New image storage** to **Local** |
| Saving images or importing ZIPs feels slow | Images upload synchronously during save, and saves within one project queue | Check bandwidth and region latency between the server and bucket, and keep reverse-proxy timeouts generous for large ZIP imports |
