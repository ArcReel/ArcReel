import type { ReactNode } from "react";
import { cn } from "cn";
import type { AssetSheetType } from "@/types";
import { assetAspect, sheetPreviewStyle } from "./model/asset-type-icons";

function safeImageUrl(value: string | null | undefined): string | null {
  if (!value || !/^(?:\/(?![/\\])|https?:\/\/|blob:)/i.test(value)) return null;
  try {
    const url = new URL(value, window.location.origin);
    return ["http:", "https:", "blob:"].includes(url.protocol) ? url.href : null;
  } catch {
    return null;
  }
}

export function AssetThumb({
  type, imageUrl: source, eager = false, alt, fallback, className, preview = false,
}: {
  type: AssetSheetType;
  eager?: boolean;
  imageUrl: string | null | undefined;
  alt: string;
  fallback: ReactNode;
  className?: string;
  preview?: boolean;
}) {
  const imageUrl = safeImageUrl(source);
  return (
    <div style={preview ? sheetPreviewStyle(type) : { aspectRatio: assetAspect[type] }}
      className={cn("relative grid w-full place-items-center overflow-hidden text-muted-foreground",
        preview && "mx-auto max-h-[300px] shrink-0", (!preview || !imageUrl) && "bg-muted", className)}>
      {imageUrl ? (
        <img src={imageUrl} alt={alt} loading={eager ? "eager" : "lazy"} decoding={eager ? "sync" : "async"}
          className={cn("absolute inset-0 size-full", preview ? "object-contain" : "object-cover")} />
      ) : fallback}
    </div>
  );
}
