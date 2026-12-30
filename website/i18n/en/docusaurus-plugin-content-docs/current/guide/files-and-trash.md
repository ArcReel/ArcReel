---
id: files-and-trash
title: Project files and trash
description: Inspect project file roles, restore deleted items or projects from trash, and check retention limits.
sidebar_position: 11
---

# Project files and trash {#files-and-trash}

This page describes file roles in the project file viewer, how project trash and deleted projects restore, retention periods, and what the Agent can delete. Every deletion inside a project, whether triggered by you, the Agent, or a project upgrade, becomes a deletion record in project trash for 30 days.

## File view {#file-view}

Open **Project Settings → Files & backup** from the project sidebar. Click **Export backup** to download a project ZIP. Download final cuts and Jianying drafts separately from the **Edit** stage if you want to keep them. If a registered asset image is missing on disk with no recoverable version, export warns about the missing path and skips that image without altering the project.

Use **Project files** to browse folders and file sizes. Expand **System files** at the bottom of the tree to inspect hidden directories and `AGENTS.md`. Infrastructure files such as locks, migration backups, and internal metadata are hidden. Select a file to preview images, videos, audio, and text. Oversized files disable inline preview, but every file supports download. Click **Back to studio** in the sidebar to return to your previous episode and view.

ArcReel assigns each file a role based on live references in project data.

| Role | Meaning | Deletable in file view |
| --- | --- | --- |
| Structure file | Core project data such as `project.json`, scripts, version history, artifact manifests, and edit timelines | No |
| Referenced file | Files currently used by the project, such as storyboard images, videos, and asset sheets | No (jump to owning screen) |
| History version | A saved version in version history | Yes, except the current version |
| Unreferenced file | Files not referenced by project data, manifests, or version history | Yes |
| Derived file | Regenerable artifacts such as thumbnails | No |
| Agent config | `AGENTS.md`, `skills-lock.json`, `.agents/`, `.arcreel/skills`, `CLAUDE.md`, and `.claude/` | No |
| Project memory | Agent project memory files | No (edit in project memory) |

Referenced files link directly to their owning screen (assets, shots, grids, episodes, edit timelines, or project settings). Select an unreferenced file or non-current history version and click **Move to project trash**. An inline **Restore** action lets you undo right away. Multi-file deletions create one record per file so you can restore individual files. History versions cannot be deleted while a generation save or version rollback is in progress.

## Project trash and restore rules {#trash-and-restore}

Deleting episodes, assets, shots, source files, or edit timelines moves them into **Project trash** under **Project Settings → Files & backup**. Each record lists the item name, deletion time, actor, and size. Older versions created by regeneration or image editing stay in version history and do not enter trash. Project trash is excluded from the file tree and from project ZIP backups.

Restoring follows four rules.

- **Additive only.** ArcReel reuses free original names or IDs and appends ` (n)` or allocates a new ID on conflict.
- **Shot numbers are never reused.** Restored shots always receive a new shot number so timeline clips referencing the old shot stay marked deleted instead of inheriting mismatched trims.
- **Currency checks still run.** Restored artifacts check against current inputs and show as stale if upstream inputs changed.
- **Record cleanup.** Structural restores remove the deletion record. Degraded file-only restores keep the record so you can download remaining structural files.

### Restore behavior by object type {#restore-by-object}

| Object type | Deletion and restore behavior |
| --- | --- |
| Files and history versions | Restores to the original path if free. If a current file occupies that path, restores as a history version; otherwise restores as `name (n)`. |
| Episodes | Bundles the episode source, script, timelines, renders, grids, and shot media into one record. Restores with the original episode ID at the end of episode order without changing the whole-source split position. |
| Assets, character looks, and scene variants | Deleting an asset bundles its sheet, source images, reference audio, version history, and all looks or variants. Name checks are case-insensitive. Restoring with the original name reconnects script references. Restoring a look or variant on its own requires the parent character or scene to exist. |
| Merged assets | Moves the merged asset's description, sheet, voice, and source images to trash. Restoring adds the asset back without rewriting script references or moving migrated looks or variants back from the kept asset. |
| Shots | Bundles storyboard image, end frame, video, narration, and version history. Restores near the original position with a new shot number, detached from its old grid. Derived files such as subtitles regenerate as needed. |
| Grids, end frames, and reference audio | Reattaches if the parent exists and the slot is free. Degrades to file-only restore if the parent is gone. |
| Source files | Restores together with the original upload, renaming both on conflict. Existing episode source text is not overwritten. |
| Edit timelines | Bundles all revisions, final cuts, and Jianying draft registrations. Reuses the original ID if free and appends a number on name conflict. |
| Project memory and Agent config | New memory entries archive instead of entering trash. Resetting the built-in Agent profile bundles customized files and project-only skills into one trash record. |
| Target deleted during generation | If a target is deleted while a job runs, the result goes to trash labeled as target deleted and the job counts as succeeded. Restore the target first if it is also in trash. |

### When structural restore is unavailable {#degraded}

Restore degrades to file-only recovery when a record comes from an older upgrade format or its parent object (such as a look's character, a variant's scene, or a grid's episode) was permanently deleted. Media files return to disk, while structural files such as scripts or timelines remain downloadable from the record.

If the parent object is still in project trash, ArcReel does not degrade. It prompts you to restore the parent first. Disk space or permission errors abort the restore and leave the record intact for retry.

## Retention, permanent deletion, and backups {#retention-and-backups}

Deletion records stay in project trash for 30 days and are purged automatically at startup and on a schedule. You can permanently delete a single record or click **Empty project trash**. Both actions are irreversible, require confirmation, and are available only in the UI.

Project trash lives in `.arcreel/trash/` inside each project folder. Backing up the local ArcReel data directory preserves local files and trash records, but it does **not** include images stored exclusively in remote object storage. Project trash keeps only bucket object references for remote images, not local copies. When object storage is enabled, back up `arcreel-materials/` in your bucket or enable bucket versioning as well. See [Object storage and media storage](../ops/object-storage.md) and [Backup and upgrade](../ops/backup-and-upgrade.md). Restoring a backup does not reset the 30-day retention clock.

## Deleted projects {#deleted-projects}

Deleting a project, or overwriting an existing project when importing a backup, moves the project and its project trash to **Settings → Storage & Trash → Trash → Deleted projects** for 30 days and cancels queued tasks.

From **Deleted projects**, restore the whole project or permanently delete it after confirmation. Restoring creates a new project without touching existing ones and appends a suffix if the name is already taken. Operations that finish after you leave the page report their outcome in workspace notifications for the current login session.

## Agent deletion and restore boundaries {#agent}

- The Agent cannot delete or overwrite project media or version history with file tools or shell commands. It can act only through project trash.
- When you explicitly ask, the Agent can move unreferenced files or non-current history versions to project trash. Referenced files are rejected.
- Structural Agent actions such as removing shots, overwriting a formal script, merging assets, or replacing source text also move prior content to project trash with the Agent listed as actor.
- The Agent can list and restore trash records in chat, except records created by overwriting a formal script, which you download individually from project trash.
- The Agent cannot permanently delete records or empty project trash.

## Limits at a glance {#limits}

| Item | Limit |
| --- | --- |
| Single image upload or provider asset library import | `30 MB` maximum |
| Project trash and deleted projects retention | `30` days before automatic purge |
| Custom endpoint trial-run result retention | `24` hours |
