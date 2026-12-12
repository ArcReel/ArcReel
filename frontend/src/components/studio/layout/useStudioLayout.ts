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
 * 读取视口宽度与根字号后计算列宽方案。必须在 useStudioGlassScope() 之后调用：
 * 根字号随作用域生效，布局在首帧绘制前按作用域内的字号测量。
 */
export function useStudioLayout(input: Omit<StudioLayoutInput, "viewportWidth" | "rootFontSize">): StudioLayoutPlan {
  const [viewport, setViewport] = useState<Viewport>({ width: 1440, rootFontSize: 14 });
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
  return planStudioLayout({ ...input, viewportWidth: viewport.width, rootFontSize: viewport.rootFontSize });
}
