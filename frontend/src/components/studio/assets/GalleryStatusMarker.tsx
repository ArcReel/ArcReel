import { useTranslation } from "react-i18next";
import { cn } from "cn";
import type { GalleryMarker } from "./model/gallery-model";

const TONE: Record<GalleryMarker, string> = {
  current: "text-primary",
  blocked: "text-warn",
  generating: "text-primary",
  "no-description": "text-warn",
  missing: "text-subtle-foreground",
  description: "text-warn",
  stale: "text-warn",
};

export function GalleryStatusMarker({ marker, className }: { marker: GalleryMarker; className?: string }) {
  const { t } = useTranslation("assets");
  return (
    <span
      className={cn(
        "inline-flex h-5 items-center gap-1.5 rounded-md bg-background px-1.5 text-xs font-medium",
        TONE[marker],
        className,
      )}
    >
      <span aria-hidden className={cn("size-1.5 rounded-full bg-current", marker === "generating" && "animate-breath")} />
      {t(`gallery_marker.${marker}`)}
    </span>
  );
}
