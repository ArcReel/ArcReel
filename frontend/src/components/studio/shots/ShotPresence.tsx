import { useEffect, useState, type ReactNode } from "react";
import { useStudioGlassReduced } from "@/studio-glass";

/** 退出时保留最后一帧内容，立即交还交互权。重新打开会中断退场并复用同一层。 */
export function ShotPresence({ children, className, instant = false }: {
  children: ReactNode; className: string; instant?: boolean;
}) {
  const reduced = useStudioGlassReduced("motion");
  const [last, setLast] = useState(children);
  const open = !!children;
  const skip = instant || reduced;
  if (open && children !== last) setLast(children);
  if (!open && skip && last) setLast(null);

  useEffect(() => {
    if (open || !last || skip) return;
    // 被遮挡或浏览器没有启动过渡时，transitionend 可能不会触发。
    const timer = window.setTimeout(() => setLast(null), 180);
    return () => window.clearTimeout(timer);
  }, [open, last, skip]);

  if (!open && (!last || skip)) return null;
  return <div className={className} data-instant={skip || undefined} inert={!open} aria-hidden={!open || undefined}
    onTransitionEnd={(e) => {
      if (!open && e.target === e.currentTarget && e.propertyName === "opacity") setLast(null);
    }}>
    {open ? children : last}
  </div>;
}
