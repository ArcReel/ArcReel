import type { ReactNode } from "react";

// 加载态与实屏共用同一组尺寸容器，画框同时受可用宽、高约束。
export function PreviewCanvas({ shotId, children }: { shotId?: string; children: ReactNode }) {
  return <div data-preview-shot={shotId} className="relative flex min-h-0 flex-1 items-center justify-center overflow-hidden bg-muted/65 p-3 dark:bg-[#0D0F13] [container-type:size]">
    {children}
  </div>;
}

export function PreviewGrid({ compare, portrait, children }: { compare?: boolean; portrait: boolean; children: ReactNode }) {
  const panes = portrait ? "grid-cols-2" : "shot-landscape";
  return <div className={`shot-preview grid size-full gap-[12px] ${compare ? panes : "grid-cols-1"}`}>
    {children}
  </div>;
}

export function StageFrame({ portrait, tag, children }: { portrait: boolean; tag?: string; children?: ReactNode }) {
  return (
    <div className="flex min-h-0 min-w-0 items-center justify-center [container-type:size]">
      <div className="surface-media relative overflow-hidden rounded-2xl shadow-[0_1px_2px_rgba(0,0,0,0.08),0_22px_50px_-22px_rgba(0,0,0,0.42)] ring-1 ring-black/8 dark:shadow-[0_0_0_1px_rgba(255,255,255,0.07),0_24px_56px_-20px_rgba(0,0,0,0.85)] dark:ring-white/8"
        style={{ aspectRatio: portrait ? "9/16" : "16/9", height: portrait ? "min(100cqh, 100cqw * 16 / 9)" : "min(100cqh, 100cqw * 9 / 16)" }}>
        {children}
        {tag && <span className="pointer-events-none absolute top-2 left-2">
          <span className="glass-media inline-block rounded-full px-2.5 py-1 text-xs font-medium">{tag}</span>
        </span>}
      </div>
    </div>
  );
}
