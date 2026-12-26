import { useRef, type PointerEvent } from "react";

/** 只认单指横滑。第二根手指落下后，即使先抬起也不能把捏合误判成换镜。 */
export function useShotSwipe(step: (delta: number) => void, enabled = true) {
  const start = useRef<{ id: number; x: number; y: number } | null>(null);
  return {
    onPointerDownCapture(event: PointerEvent) {
      if (event.pointerType !== "touch") return;
      const control = event.target instanceof Element &&
        event.target.closest("button:not([data-preview-media]), [role=slider], input, a, video[controls]");
      start.current = enabled && !control && !start.current && event.isPrimary
        ? { id: event.pointerId, x: event.clientX, y: event.clientY } : null;
    },
    onPointerCancel() {
      start.current = null;
    },
    onPointerUp(event: PointerEvent) {
      const point = start.current;
      if (!point || point.id !== event.pointerId) return;
      start.current = null;
      const dx = event.clientX - point.x;
      if (enabled && Math.abs(dx) >= 40 && Math.abs(dx) > Math.abs(event.clientY - point.y) * 1.5) {
        step(dx < 0 ? 1 : -1);
      }
    },
  };
}
