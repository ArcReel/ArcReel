import { useStudioStore } from "../studio-store";
import { useLayoutEffect, useState } from "react";
import { planStudioLayout, type StudioLayoutInput, type StudioLayoutPlan } from "./plan-layout";

interface Viewport {
  width: number;
  rootFontSize: number;
}

function measure(): Viewport {
  const root = document.documentElement;
  return { width: root.clientWidth, rootFontSize: parseFloat(getComputedStyle(root).fontSize) || 14 };
}

/**
 * 读取视口宽度与根字号后计算列宽方案。
 */
export function useStudioLayout(input: Omit<StudioLayoutInput, "viewportWidth" | "rootFontSize">): StudioLayoutPlan {
  const agentWidth = useStudioStore((s) => s.agentWidth);
  const inspectorWidth = useStudioStore((s) => s.inspectorWidth);
  const [viewport, setViewport] = useState<Viewport>(measure);
  useLayoutEffect(() => {
    let frame = 0;
    const update = () => {
      const next = measure();
      setViewport((prev) => (prev.width === next.width && prev.rootFontSize === next.rootFontSize ? prev : next));
    };
    const onResize = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(update);
    };
    update();
    window.addEventListener("resize", onResize);
    return () => {
      cancelAnimationFrame(frame);
      window.removeEventListener("resize", onResize);
    };
  }, []);
  return planStudioLayout({ ...input, agentWidth, inspectorWidth, viewportWidth: viewport.width, rootFontSize: viewport.rootFontSize });
}
