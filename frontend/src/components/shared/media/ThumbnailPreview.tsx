import {
  createContext,
  useCallback,
  useContext,
  useMemo,
  useState,
  type ReactNode,
  type RefObject,
} from "react";
import { PreviewCard } from "@base-ui/react/preview-card";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { API } from "@/api";
import { Badge } from "@/components/ui/badge";
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";

const HOVER_OPEN_DELAY_MS = 220;
const HOVER_CLOSE_DELAY_MS = 100;

export interface ThumbnailPreviewItem {
  fullSrc: string;
  previewSrc: string;
  thumbSrc: string;
  title: string;
  badge?: string;
  description?: string;
}

export function buildProjectThumbnailPreview({
  projectName,
  path,
  fingerprint,
  title,
  thumbWidth = 160,
  badge,
  description,
}: {
  projectName: string;
  path: string;
  fingerprint: number | null;
  title: string;
  thumbWidth?: 160 | 320;
  badge?: string;
  description?: string;
}): ThumbnailPreviewItem {
  return {
    thumbSrc: API.getFileUrl(projectName, path, fingerprint, { width: thumbWidth }),
    previewSrc: API.getFileUrl(projectName, path, fingerprint, { width: 1280 }),
    fullSrc: API.getFileUrl(projectName, path, fingerprint),
    title,
    badge,
    description,
  };
}

interface ThumbnailPreviewContextValue {
  handle: PreviewCard.Handle<ThumbnailPreviewItem>;
  openFullscreen: (item: ThumbnailPreviewItem) => void;
}

const ThumbnailPreviewContext = createContext<ThumbnailPreviewContextValue | null>(null);

function ProgressivePreviewImage({
  thumbSrc,
  previewSrc,
  alt,
}: {
  thumbSrc: string;
  previewSrc: string;
  alt: string;
}) {
  const [loadedSrc, setLoadedSrc] = useState<string | null>(null);
  const hiResReady = loadedSrc === previewSrc;

  return (
    <div className="relative flex max-h-80 w-full items-center justify-center overflow-hidden rounded-md bg-muted/40">
      {!hiResReady && (
        <img
          src={thumbSrc}
          alt=""
          aria-hidden="true"
          className="max-h-80 w-full object-contain"
        />
      )}
      <img
        src={previewSrc}
        alt={alt}
        decoding="async"
        onLoad={() => setLoadedSrc(previewSrc)}
        className={cn(
          "max-h-80 w-full object-contain",
          !hiResReady && "absolute inset-0 size-full opacity-0",
        )}
      />
    </div>
  );
}

export interface ThumbnailPreviewGroupProps {
  children: ReactNode;
  side?: "top" | "bottom" | "left" | "right";
  align?: "start" | "center" | "end";
  sideOffset?: number;
  anchor?: Element | null;
  finalFocus?: RefObject<HTMLElement | null> | boolean;
  onFullscreenOpenChange?: (open: boolean) => void;
}

export function ThumbnailPreviewGroup({
  children,
  side = "top",
  align = "center",
  sideOffset = 8,
  anchor,
  finalFocus,
  onFullscreenOpenChange,
}: ThumbnailPreviewGroupProps) {
  const [handle] = useState(() => PreviewCard.createHandle<ThumbnailPreviewItem>());
  const [fullscreenItem, setFullscreenItem] = useState<ThumbnailPreviewItem | null>(null);

  const openFullscreen = useCallback(
    (item: ThumbnailPreviewItem) => {
      handle.close();
      onFullscreenOpenChange?.(true);
      setFullscreenItem(item);
    },
    [handle, onFullscreenOpenChange],
  );

  const closeFullscreen = useCallback(() => {
    setFullscreenItem(null);
    onFullscreenOpenChange?.(false);
  }, [onFullscreenOpenChange]);

  const contextValue = useMemo(
    () => ({ handle, openFullscreen }),
    [handle, openFullscreen],
  );

  return (
    <ThumbnailPreviewContext.Provider value={contextValue}>
      {children}

      <PreviewCard.Root handle={handle}>
        {({ payload }) =>
          payload ? (
            <PreviewCard.Portal>
              <PreviewCard.Positioner
                side={side}
                align={align}
                sideOffset={sideOffset}
                anchor={anchor ?? undefined}
                collisionPadding={12}
                className="pointer-events-none isolate z-overlay"
              >
                <PreviewCard.Popup
                  data-slot="thumbnail-preview-card"
                  className="pointer-events-none w-96 max-w-[calc(100dvw-1.5rem)] origin-(--transform-origin) rounded-lg bg-popover p-2 text-sm text-popover-foreground shadow-overlay ring-1 ring-foreground/10 outline-hidden duration-fast data-open:animate-in data-open:fade-in-0 data-open:zoom-in-95 data-closed:animate-out data-closed:fade-out-0 data-closed:zoom-out-95"
                >
                  <ProgressivePreviewImage
                    thumbSrc={payload.thumbSrc}
                    previewSrc={payload.previewSrc}
                    alt={payload.title}
                  />
                  <div className="mt-2 flex flex-col gap-0.5 px-1">
                    <div className="flex items-start gap-1.5">
                      <p className="min-w-0 flex-1 break-words text-xs font-medium text-foreground">
                        {payload.title}
                      </p>
                      {payload.badge && <Badge variant="secondary">{payload.badge}</Badge>}
                    </div>
                    {payload.description && (
                      <p className="line-clamp-3 text-xs leading-relaxed break-words text-muted-foreground">
                        {payload.description}
                      </p>
                    )}
                  </div>
                </PreviewCard.Popup>
              </PreviewCard.Positioner>
            </PreviewCard.Portal>
          ) : null
        }
      </PreviewCard.Root>

      <Dialog
        open={fullscreenItem !== null}
        onOpenChange={(nextOpen) => {
          if (!nextOpen) closeFullscreen();
        }}
      >
        <DialogContent size="viewer" className="dark" finalFocus={finalFocus}>
          <DialogHeader>
            <DialogTitle>{fullscreenItem?.title ?? ""}</DialogTitle>
          </DialogHeader>
          <DialogBody>
            {fullscreenItem && (
              <img
                src={fullscreenItem.fullSrc}
                alt={fullscreenItem.title}
                className="size-full object-contain"
              />
            )}
          </DialogBody>
        </DialogContent>
      </Dialog>
    </ThumbnailPreviewContext.Provider>
  );
}

export function useThumbnailPreviewFullscreen(): ((item: ThumbnailPreviewItem) => void) | null {
  const ctx = useContext(ThumbnailPreviewContext);
  return ctx?.openFullscreen ?? null;
}

export interface ThumbnailPreviewButtonProps {
  item: ThumbnailPreviewItem;
  children: ReactNode;
  className?: string;
  ariaLabel?: string;
  tabIndex?: number;
  stopPropagation?: boolean;
  preventFocusOnMouseDown?: boolean;
}

export function ThumbnailPreviewButton({
  item,
  children,
  className,
  ariaLabel,
  tabIndex,
  stopPropagation = false,
  preventFocusOnMouseDown = false,
}: ThumbnailPreviewButtonProps) {
  const { t } = useTranslation("dashboard");
  const ctx = useContext(ThumbnailPreviewContext);
  if (!ctx) {
    return (
      <ThumbnailPreviewGroup>
        <ThumbnailPreviewButton
          item={item}
          className={className}
          ariaLabel={ariaLabel}
          tabIndex={tabIndex}
          stopPropagation={stopPropagation}
          preventFocusOnMouseDown={preventFocusOnMouseDown}
        >
          {children}
        </ThumbnailPreviewButton>
      </ThumbnailPreviewGroup>
    );
  }

  return (
    <PreviewCard.Trigger
      handle={ctx.handle}
      payload={item}
      delay={HOVER_OPEN_DELAY_MS}
      closeDelay={HOVER_CLOSE_DELAY_MS}
      render={
        <button
          type="button"
          tabIndex={tabIndex}
          aria-label={ariaLabel ?? t("image_fullscreen_preview", { name: item.title })}
          onMouseDown={preventFocusOnMouseDown ? (e) => e.preventDefault() : undefined}
          onClick={(e) => {
            if (stopPropagation) e.stopPropagation();
            ctx.openFullscreen(item);
          }}
          className={cn(
            "focus-ring cursor-zoom-in transition-colors duration-fast",
            className,
          )}
        />
      }
    >
      {children}
    </PreviewCard.Trigger>
  );
}

export interface ThumbnailHoverTriggerProps {
  item: ThumbnailPreviewItem;
  children: ReactNode;
  className?: string;
}

export function ThumbnailHoverTrigger({
  item,
  children,
  className,
}: ThumbnailHoverTriggerProps) {
  const ctx = useContext(ThumbnailPreviewContext);
  if (!ctx) {
    return (
      <ThumbnailPreviewGroup>
        <ThumbnailHoverTrigger item={item} className={className}>
          {children}
        </ThumbnailHoverTrigger>
      </ThumbnailPreviewGroup>
    );
  }

  return (
    <PreviewCard.Trigger
      handle={ctx.handle}
      payload={item}
      delay={HOVER_OPEN_DELAY_MS}
      closeDelay={HOVER_CLOSE_DELAY_MS}
      render={<span className={cn("inline-flex", className)} />}
    >
      {children}
    </PreviewCard.Trigger>
  );
}
