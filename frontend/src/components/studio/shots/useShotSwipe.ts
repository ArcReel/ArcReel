import { useRef, type PointerEvent } from "react";

interface Swipe {
  id: number;
  x: number;
  y: number;
  frame: HTMLElement | null;
}

/** 只认单指横滑。第二根手指落下后，即使先抬起也不能把捏合误判成换镜。 */
export function useShotSwipe(step: (delta: number) => void, enabled = true, track = false) {
  const start = useRef<Swipe | null>(null);
  function reset() {
    const frame = start.current?.frame;
    if (frame) {
      frame.style.transition = "";
      frame.style.transform = "";
    }
    start.current = null;
  }
  return {
    onPointerDownCapture(event: PointerEvent) {
      if (event.pointerType !== "touch") return;
      const control = event.target instanceof Element &&
        event.target.closest("button:not([data-preview-media]), [role=slider], input, a, video[controls]");
      if (!enabled || control || start.current || !event.isPrimary) return reset();
      const motion = track && document.documentElement.dataset.sgMotion !== "reduce" &&
        !window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
      start.current = {
        id: event.pointerId, x: event.clientX, y: event.clientY,
        frame: motion ? event.currentTarget.querySelector<HTMLElement>(".shot-preview") : null,
      };
    },
    onPointerMove(event: PointerEvent) {
      const point = start.current;
      if (!point?.frame || point.id !== event.pointerId) return;
      const dx = event.clientX - point.x;
      if (!point.frame.style.transform) {
        if (Math.abs(dx) < 6 || Math.abs(dx) <= Math.abs(event.clientY - point.y) * 1.5) return;
        event.currentTarget.setPointerCapture(event.pointerId);
        point.frame.style.transition = "none";
      }
      point.frame.style.transform = `translate3d(${dx * 0.35}px, 0, 0)`;
    },
    onPointerCancel: reset,
    onLostPointerCapture(event: PointerEvent) {
      if (event.target === event.currentTarget && start.current?.id === event.pointerId) reset();
    },
    onPointerUp(event: PointerEvent) {
      const point = start.current;
      if (!point || point.id !== event.pointerId) return;
      reset();
      const dx = event.clientX - point.x;
      if (enabled && Math.abs(dx) >= 40 && Math.abs(dx) > Math.abs(event.clientY - point.y) * 1.5) {
        step(dx < 0 ? 1 : -1);
      }
    },
  };
}
