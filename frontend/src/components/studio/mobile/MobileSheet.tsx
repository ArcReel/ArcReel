import { Dialog } from "@base-ui/react/dialog";
import { cn } from "cn";
import { useLayoutEffect, useRef, type PointerEvent, type ReactNode } from "react";

type MobileSheetProps = {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  "aria-label": string;
  "data-testid"?: string;
  onOpenChangeComplete?: (open: boolean) => void;
  keepMounted?: boolean;
  scrollable?: boolean;
  className?: string;
  children: ReactNode;
} & (
  | { side: "bottom"; height?: "auto" | "tall" | "full" }
  | { side: "left"; height?: never }
);

interface Drag {
  pointerId: number;
  x: number;
  y: number;
  startedAt: number;
  size: number;
  dragging: boolean;
}

const heights = {
  auto: "max-h-[94dvh]",
  tall: "max-h-[88dvh]",
  full: "h-[94dvh]",
};

export function MobileSheet({
  open,
  onOpenChange,
  side,
  height = "auto",
  onOpenChangeComplete,
  keepMounted,
  scrollable = false,
  className,
  children,
  "aria-label": label,
  "data-testid": testId,
}: MobileSheetProps) {
  const panel = useRef<HTMLDivElement>(null);
  const scrim = useRef<HTMLDivElement>(null);
  const drag = useRef<Drag | null>(null);
  const bottom = side === "bottom";

  function resetDrag() {
    drag.current = null;
    if (panel.current) {
      panel.current.style.transition = "";
      panel.current.style.transform = "";
    }
    if (scrim.current) {
      scrim.current.style.transition = "";
      scrim.current.style.opacity = "";
    }
  }

  // 受控关闭（如 Escape）也可能发生在拖动中，重新打开时不可残留位移。
  useLayoutEffect(resetDrag, [open, side]);

  function start(event: PointerEvent<HTMLDivElement>) {
    if (!open || drag.current || !event.isPrimary || event.button !== 0) return;
    const target = event.target;
    const node = event.currentTarget;
    if (!(target instanceof Element) || !node.contains(target)) return;
    if (bottom && !target.closest('[data-slot="mobile-sheet-handle"]')) return;
    if (!bottom && target.closest("input, textarea, select, [contenteditable], [aria-roledescription]")) return;

    drag.current = {
      pointerId: event.pointerId,
      x: event.clientX,
      y: event.clientY,
      startedAt: event.timeStamp,
      size: bottom ? node.offsetHeight : node.offsetWidth,
      dragging: false,
    };
    // 抽屉内的点击仍需落在原控件上，横向滑动明确后才捕获。
    if (bottom) node.setPointerCapture(event.pointerId);
  }

  function move(event: PointerEvent<HTMLDivElement>) {
    const state = drag.current;
    if (!state || state.pointerId !== event.pointerId) return;
    const node = event.currentTarget;
    const dx = state.x - event.clientX;
    const dy = event.clientY - state.y;
    const distance = bottom ? dy : dx;
    if (!state.dragging) {
      if (Math.abs(distance) < 6) return;
      if (!bottom && Math.abs(dy) > Math.abs(dx)) return resetDrag();
      if (!bottom) node.setPointerCapture(event.pointerId);
      state.dragging = true;
      node.style.transition = "none";
      if (scrim.current) scrim.current.style.transition = "none";
    }

    const offset = distance < 0 ? -Math.pow(-distance, 0.72) : distance;
    node.style.transform = bottom ? `translate3d(0, ${offset}px, 0)` : `translate3d(${-offset}px, 0, 0)`;
    if (scrim.current && state.size > 0) {
      scrim.current.style.opacity = String(1 - Math.min(1, Math.max(0, distance / state.size)));
    }
  }

  function finish(event: PointerEvent<HTMLDivElement>) {
    const state = drag.current;
    if (!state || state.pointerId !== event.pointerId) return;
    resetDrag();
    if (!state.dragging || event.type !== "pointerup") return;
    const distance = bottom ? event.clientY - state.y : state.x - event.clientX;
    const velocity = distance / Math.max(1, event.timeStamp - state.startedAt);
    if (velocity > 0.11 || distance > Math.min(140, state.size * 0.28)) onOpenChange(false);
  }

  return (
    <Dialog.Root open={open} onOpenChange={onOpenChange} onOpenChangeComplete={onOpenChangeComplete}>
      <Dialog.Portal keepMounted={keepMounted}>
        <Dialog.Backdrop ref={scrim} className="sg-mobile-scrim fixed inset-0 z-overlay bg-scrim" />
        <Dialog.Popup
          ref={panel}
          data-testid={testId}
          initialFocus={panel}
          aria-label={label}
          aria-modal={open || undefined}
          aria-hidden={!open || undefined}
          inert={!open}
          className={cn(
            "fixed z-overlay flex flex-col overflow-hidden bg-popover pb-safe text-popover-foreground shadow-overlay outline-none",
            bottom
              ? ["sg-mobile-sheet inset-x-0 bottom-0 rounded-t-[1.5rem] px-safe", heights[height]]
              : "sg-mobile-drawer-left top-0 left-0 h-dvh w-[min(86vw,21rem)] max-w-[calc(100vw-2.5rem)] touch-pan-y pt-safe pl-[var(--safe-left)]",
            className,
          )}
          onPointerDown={start}
          onPointerMove={move}
          onPointerUp={finish}
          onPointerCancel={finish}
          onLostPointerCapture={(event) => {
            if (event.target === event.currentTarget) finish(event);
          }}
        >
          {bottom && (
            <div data-slot="mobile-sheet-handle" aria-hidden className="grid h-[44px] shrink-0 touch-none place-items-center select-none">
              <span className="h-[4px] w-[36px] rounded-full bg-foreground/25" />
            </div>
          )}
          <div
            className={cn(
              "flex min-h-0 flex-col overscroll-contain",
              bottom && height === "auto" ? "flex-auto" : "flex-1",
              scrollable ? "overflow-y-auto" : "overflow-hidden",
              !bottom && "touch-pan-y",
            )}
          >
            {children}
          </div>
        </Dialog.Popup>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
