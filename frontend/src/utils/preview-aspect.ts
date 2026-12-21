import type { ProjectData } from "@/types/project";

export type PreviewAspect = `${number}:${number}`;

export function previewAspect(
  project: Pick<ProjectData, "aspect_ratio" | "content_mode"> | null | undefined,
  media: "storyboard" | "video" = "storyboard",
): PreviewAspect {
  const aspect = project?.aspect_ratio;
  const raw = typeof aspect === "string" ? aspect : aspect?.[media] ?? aspect?.storyboard ?? aspect?.video;
  const [width, height, extra] = raw?.split(":").map(Number) ?? [];
  if (extra === undefined && width > 0 && height > 0 && Number.isFinite(width) && Number.isFinite(height)) {
    return `${width}:${height}`;
  }
  const mode = project?.content_mode ?? "narration";
  return mode === "narration" || mode === "ad" ? "9:16" : "16:9";
}

export function aspectValue(aspect: PreviewAspect) {
  const [width, height] = aspect.split(":").map(Number);
  return width / height;
}
