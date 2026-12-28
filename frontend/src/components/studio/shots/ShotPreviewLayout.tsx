import { createContext, useState, type ReactNode } from "react";
import { useShotSwipe } from "./useShotSwipe";
import { aspectValue, type PreviewAspect } from "@/utils/preview-aspect";

type ActionTarget = HTMLDivElement | null;
export const PreviewActions = createContext<{
  image: ActionTarget;
  video: ActionTarget;
  setImage: (node: ActionTarget) => void;
  setVideo: (node: ActionTarget) => void;
} | null>(null);

export function PreviewActionsProvider({ children }: { children: ReactNode }) {
  const [image, setImage] = useState<ActionTarget>(null);
  const [video, setVideo] = useState<ActionTarget>(null);
  return <PreviewActions.Provider value={{ image, video, setImage, setVideo }}>{children}</PreviewActions.Provider>;
}

// 加载态与实屏共用同一组尺寸容器，画框同时受可用宽、高约束。
export function PreviewCanvas({ shotId, children, onStep, loading, trackSwipe }: { trackSwipe?: boolean; loading?: boolean; shotId?: string; children: ReactNode; onStep?: (delta: number) => void }) {
  const swipe = useShotSwipe(delta => onStep?.(delta), !!onStep, trackSwipe);
  return <div {...swipe} data-preview-shot={shotId} className={`relative flex min-h-0 flex-1 touch-pan-y touch-pinch-zoom items-center justify-center overflow-hidden bg-muted/65 p-3 [container-type:size] ${loading ? "md:dark:bg-[#0D0F13]" : "dark:bg-[#0D0F13]"}`}>
    {children}
  </div>;
}

export function PreviewGrid({ compare, portrait, children }: { compare?: boolean; portrait: boolean; children: ReactNode }) {
  const panes = portrait ? "grid-cols-2" : "shot-landscape";
  return <div className={`shot-preview grid size-full gap-[12px] ${compare ? panes : "grid-cols-1"}`}>
    {children}
  </div>;
}

export function StageFrame({ aspect, tag, children, loading }: { loading?: boolean; aspect: PreviewAspect; tag?: string; children?: ReactNode }) {
  return (
    <div className="flex min-h-0 min-w-0 items-center justify-center [container-type:size]">
      <div className={`relative max-h-full max-w-full overflow-hidden rounded-2xl shot-frame ${loading ? "max-md:bg-muted/60 md:surface-media" : "surface-media"}`}
        style={{ aspectRatio: aspect.replace(":", "/"), height: `min(100cqh, 100cqw / ${aspectValue(aspect)})` }}>
        {children}
        {tag && <span className="pointer-events-none absolute top-2 left-2">
          <span className="glass-media inline-block rounded-full px-2.5 py-1 text-xs font-medium">{tag}</span>
        </span>}
      </div>
    </div>
  );
}
