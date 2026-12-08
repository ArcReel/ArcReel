import { EPISODE_VIEW_PARAM, episodeEditViewPath, projectSettingsPath, projectWorkspacePath } from "@/app-routes";
import { episodesViewPath } from "@/components/canvas/episodes/episodes-view-model";
import type { FileViewEntry, FileViewOwner, WorkspaceFocusTargetInput } from "@/types";
import { assetNotificationTarget } from "@/utils/tasks/task-target";

export type FilePreviewKind = "image" | "video" | "audio" | "text";

export function canDeleteFile(entry: FileViewEntry): boolean {
  if (entry.type !== "file") return false;
  return (entry.role === "history" && !entry.is_current) || (entry.role === "unreferenced" && entry.owner?.kind !== "source");
}

const PREVIEW_KINDS: Record<string, FilePreviewKind> = {
  png: "image",
  jpg: "image",
  jpeg: "image",
  webp: "image",
  gif: "image",
  mp4: "video",
  webm: "video",
  mov: "video",
  wav: "audio",
  mp3: "audio",
  m4a: "audio",
  ogg: "audio",
  txt: "text",
  md: "text",
  json: "text",
  py: "text",
  yaml: "text",
  yml: "text",
  srt: "text",
  csv: "text",
  log: "text",
};

export const TEXT_PREVIEW_MAX_BYTES = 1024 * 1024;

export function previewKind(name: string): FilePreviewKind | null {
  const dot = name.lastIndexOf(".");
  return dot < 0 ? null : (PREVIEW_KINDS[name.slice(dot + 1).toLowerCase()] ?? null);
}

export interface OwnerTarget {
  href: string;
  labelKey: string;
  focus?: WorkspaceFocusTargetInput;
}

const CROSS_ROUTE_FOCUS_TIMEOUT_MS = 15_000;

export function crossRouteFocus(
  focus: WorkspaceFocusTargetInput,
  projectName: string,
  now = Date.now(),
): WorkspaceFocusTargetInput {
  return { ...focus, project: projectName, expires_at: now + CROSS_ROUTE_FOCUS_TIMEOUT_MS };
}

export function ownerTarget(owner: FileViewOwner | null | undefined, projectName: string): OwnerTarget | null {
  const target = workspaceOwnerTarget(owner, projectName);
  if (!target) return null;
  return {
    ...target,
    href: target.href.startsWith("~") ? target.href : `~${projectWorkspacePath(projectName, target.href)}`,
  };
}

function workspaceOwnerTarget(owner: FileViewOwner | null | undefined, projectName: string): OwnerTarget | null {
  if (!owner) return null;
  const episodePath = owner.episode === undefined ? null : `/episodes/${owner.episode}`;
  switch (owner.kind) {
    case "asset": {
      if (!owner.asset_type || !owner.id) return null;
      const target = assetNotificationTarget(owner.asset_type, owner.id);
      return { href: target.route, labelKey: "file_view_open_asset", focus: target };
    }
    case "segment":
    case "reference_unit":
    case "grid": {
      if (!episodePath || !owner.id) return null;
      const href = owner.kind === "grid" ? `${episodePath}?${EPISODE_VIEW_PARAM}=grid` : episodePath;
      const focus = { type: owner.kind, id: owner.id, route: href };
      return { href, labelKey: `file_view_open_${owner.kind}`, focus };
    }
    case "episode":
      return episodePath ? { href: episodePath, labelKey: "file_view_open_episode" } : null;
    case "timeline":
      return owner.episode === undefined
        ? null
        : { href: episodeEditViewPath(owner.episode, owner.id), labelKey: "file_view_open_timeline" };
    case "source":
      return { href: episodesViewPath(), labelKey: "file_view_open_source" };
    case "memory":
      return {
        href: `~${projectSettingsPath(projectName, "memory", owner.id ? { file: owner.id } : {})}`,
        labelKey: "file_view_open_memory",
      };
    case "project":
      return { href: `~${projectSettingsPath(projectName)}`, labelKey: "file_view_open_project" };
  }
}
