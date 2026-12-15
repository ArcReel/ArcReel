import { useState, type ReactNode } from "react";
import { cn } from "cn";

const decodedUrls = new Set<string>();

export function CrossfadeImage({
  src,
  alt,
  fallback,
  className,
  loading,
  onError,
}: {
  src: string | null;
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
    previous: null,
  }));

  if (shown.src !== src) {
    const cached = !!src && decodedUrls.has(src);
    setShown({ src, loaded: cached, failed: false, previous: cached ? null : (shown.loaded ? shown.src : shown.previous) });
  }

  if (!src || (shown.src === src && shown.failed)) return <>{fallback}</>;

  return (
    <span className="relative block size-full">
      {shown.previous && (
        <img
          src={shown.previous}
          alt=""
          aria-hidden
          loading={loading}
          decoding="async"
          className={cn("absolute inset-0 size-full", className)}
        />
      )}
      <img
        key={src}
        src={src}
        alt={alt}
        loading={loading}
        decoding="async"
        onLoad={() => {
          decodedUrls.add(src);
          setShown((current) => (current.src === src ? { ...current, loaded: true } : current));
        }}
        onError={() => {
          setShown((current) => (current.src === src ? { ...current, failed: true, previous: null } : current));
          onError?.();
        }}
        onTransitionEnd={() => setShown((current) => (current.src === src ? { ...current, previous: null } : current))}
        className={cn(
          "relative size-full transition-opacity duration-base ease-emphasized",
          shown.loaded ? "opacity-100" : "opacity-0",
          className,
        )}
      />
    </span>
  );
}
