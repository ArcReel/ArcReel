import { useWindowChrome } from "@/desktop/host";
import type { ProjectData } from "@/types";
import { isSourceWelcome } from "../studio-context";
import type { StudioLocation } from "../studio-location";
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

/** 当前位置需要的列：阶段声明的检查器与素材库，以及分镜阶段 16:9 画幅想要的更宽舞台。 */
function stageColumns(
  location: StudioLocation,
  project?: ProjectData | null,
): Pick<StudioLayoutInput, "stage" | "inspectorKind" | "wideStage"> {
  if (location.view === "source") {
    return { stage: "source", inspectorKind: project && isSourceWelcome(project) ? "none" : "outline", wideStage: false };
  }
  const aspectRatio = project?.aspect_ratio;
  // 项目根地址在确定落地分集前显示分镜占位，预留相同的检查器宽度。
  const stage = location.view === "workbench" ? location.episode === null ? "shots" : location.stage : location.view;
  const visible = stage !== "settings" && stage !== "materials";
  return {
    stage,
    inspectorKind: !visible ? "none" : stage === "script" ? "outline" : "detail",
    wideStage: stage === "shots" && (typeof aspectRatio === "string" ? aspectRatio : aspectRatio?.video ?? aspectRatio?.storyboard) === "16:9",
  };
}

/**
 * 读取视口宽度与根字号后计算列宽方案。
 */
export function useStudioLayout(location: StudioLocation, project?: ProjectData | null, inspectorDrawerOpen = false): StudioLayoutPlan {
  const desktopChrome = useWindowChrome();
  const sidebarPreference = useStudioStore((s) => s.sidebarPreference);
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
  return planStudioLayout({
    ...stageColumns(location, project),
    agentOpen: location.session !== null,
    desktopChrome,
    sidebarPreference,
    inspectorDrawerOpen,
    agentWidth,
    inspectorWidth,
    viewportWidth: viewport.width,
    rootFontSize: viewport.rootFontSize,
  });
}
