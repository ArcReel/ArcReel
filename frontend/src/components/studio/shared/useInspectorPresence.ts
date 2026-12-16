import { useEffect, useRef, useState } from "react";
import { useStudioGlassReduced } from "@/studio-glass";

/** 关闭时立即交还交互权，保留最后的内容直到面板滑出。重新打开会取消卸载。 */
export function useInspectorPresence<T, E extends HTMLElement>(value: T | null) {
  const panel = useRef<E>(null);
  const reduced = useStudioGlassReduced("motion");
  const [last, setLast] = useState(value);
  if (value !== null && value !== last) setLast(value);
  const closing = value === null && last !== null && !reduced;
  if (value === null && reduced && last !== null) setLast(null);
  useEffect(() => {
    if (!closing) return;
    let cancelled = false;
    const transitions = panel.current?.getAnimations?.() ?? [];
    void Promise.allSettled(transitions.map(animation => animation.finished)).then(() => {
      if (!cancelled) setLast(null);
    });
    return () => { cancelled = true; };
  }, [closing]);
  return { panel, shown: closing ? last : value, closing };
}
