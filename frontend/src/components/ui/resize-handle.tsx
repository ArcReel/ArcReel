import { useRef, type PointerEvent } from "react";

interface ResizeHandleProps {
  label: string;
  edge: "left" | "right";
  width: number;
  min: number;
  max: number;
  onResize: (width: number | null) => void;
  className?: string;
  name?: string;
}

export function ResizeHandle({ label, edge, width, min, max, onResize, className, name }: ResizeHandleProps) {
  const initial = useRef<{ pointer: number; x: number; width: number } | null>(null);
  const change = (start: number, delta: number) =>
    onResize(Math.min(max, Math.max(min, Math.round(start + (edge === "right" ? delta : -delta)))));
  function end(event: PointerEvent<HTMLDivElement>) {
    if (initial.current?.pointer !== event.pointerId) return;
    initial.current = null;
    delete event.currentTarget.dataset.dragging;
  }
  return (
    // eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions, jsx-a11y/no-noninteractive-tabindex -- ARIA 窗格分隔条可聚焦，方向键调节 aria-valuenow
    <div role="separator" tabIndex={0} aria-label={label} aria-orientation="vertical"
      aria-valuenow={width} aria-valuemin={min} aria-valuemax={max} data-resize={name}
      className={`sg-resize ${className ?? ""}`}
      onDoubleClick={() => onResize(null)}
      onKeyDown={(event) => {
        if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
        event.preventDefault();
        change(width, event.key === "ArrowLeft" ? -16 : 16);
      }}
      onPointerDown={(event) => {
        if (initial.current || event.button !== 0) return;
        event.preventDefault();
        event.currentTarget.setPointerCapture(event.pointerId);
        event.currentTarget.dataset.dragging = "";
        initial.current = { pointer: event.pointerId, x: event.clientX, width };
      }}
      onPointerMove={(event) => {
        const start = initial.current;
        if (start?.pointer === event.pointerId) change(start.width, event.clientX - start.x);
      }}
      onPointerUp={end} onPointerCancel={end} onLostPointerCapture={end}
    />
  );
}
