import type { FileViewEntry } from "@/types";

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
  if (dot < 0) return null;
  const ext = name.slice(dot + 1).toLowerCase();
  return Object.hasOwn(PREVIEW_KINDS, ext) ? PREVIEW_KINDS[ext] : null;
}
