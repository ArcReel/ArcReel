import { useEffect, useRef, useState, type ReactNode } from "react";
import { cn } from "cn";

const decodedUrls = new Set<string>();

export function CrossfadeImage({
  src,
  previewSrc,
  alt,
  fallback,
  className,
  loading,
  onError,
}: {
  src: string | null;
  previewSrc?: string | null;
  alt: string;
  fallback: ReactNode;
  className?: string;
  loading?: "lazy" | "eager";
  onError?: () => void;
}) {
  const [shown, setShown] = useState<{ src: string | null; loaded: boolean; failed: boolean; previous: string | null }>(() => ({
    src,
    loaded: !!src && decodedUrls.has(src),
    failed: false,
    previous: previewSrc && decodedUrls.has(previewSrc) && src && !decodedUrls.has(src) ? previewSrc : null,
  }));

  const image = useRef<HTMLImageElement>(null);
  useEffect(() => {
    if (!shown.loaded || !shown.previous) return;
    // 主题切换可能取消淡入，减弱动态时也可能根本没有过渡。
    const transitions = image.current?.getAnimations?.().filter(animation =>
      "transitionProperty" in animation && animation.transitionProperty === "opacity",
    ) ?? [];
    void Promise.allSettled(transitions.map(animation => animation.finished)).then(() => {
      setShown(current => current === shown ? { ...current, previous: null } : current);
    });
  }, [shown]);

  if (shown.src !== src) {
    const cached = !!src && decodedUrls.has(src);
    setShown({ src, loaded: cached, failed: false, previous: cached ? null : (shown.loaded ? shown.src : shown.previous) });
  }

  if (!src || (shown.src === src && shown.failed)) return <>{fallback}</>;

  return (
    <span className="relative block size-full">
      {!shown.loaded && !shown.previous && (
        <span aria-hidden className="pointer-events-none absolute inset-0 bg-muted" />
      )}
      {shown.previous && (
        <img
          src={shown.previous}
          alt=""
          aria-hidden
          loading={loading}
          decoding="sync"
          className={cn("absolute inset-0 size-full", className)}
        />
      )}
      <img
        key={src}
        ref={image}
        src={src}
        alt={alt}
        loading={loading}
        decoding={shown.loaded ? "sync" : "async"}
        onLoad={() => {
          decodedUrls.add(src);
          setShown((current) => (current.src === src ? { ...current, loaded: true } : current));
        }}
        onError={() => {
          setShown((current) => (current.src === src ? { ...current, failed: true, previous: null } : current));
          onError?.();
        }}
        className={cn(
          "relative size-full transition-opacity duration-base ease-emphasized",
          shown.loaded ? "opacity-100" : "opacity-0",
          className,
        )}
      />
    </span>
  );
}
