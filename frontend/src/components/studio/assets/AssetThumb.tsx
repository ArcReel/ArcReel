import type { ReactNode } from "react";
import { cn } from "cn";

export function AssetThumb({
  imageUrl,
  eager = false,
  alt,
  fallback,
  className, aspectRatio,
}: {
  eager?: boolean;
  imageUrl: string | null | undefined;
  alt: string;
  fallback: ReactNode;
  className?: string; aspectRatio?: string;
}) {
  return (
    <div style={{ aspectRatio }} className={cn("flex aspect-video items-center justify-center overflow-hidden bg-muted text-muted-foreground", className)}>
      {imageUrl ? (
        <img src={imageUrl} alt={alt} loading={eager ? "eager" : "lazy"} decoding={eager ? "sync" : "async"} className={cn("size-full", aspectRatio ? "object-cover" : "object-contain")} />
      ) : (
        fallback
      )}
    </div>
  );
}
