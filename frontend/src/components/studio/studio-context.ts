import { createContext, useContext } from "react";
import type { AssistantSessionApi } from "@/hooks/useAssistantSession";
import { useProjectsStore } from "@/stores/projects-store";
import type { FocusTarget, ProjectData } from "@/types";
import type { StudioLayoutPlan } from "./layout/plan-layout";
import type { StudioLocation } from "./studio-location";

/**
 * 新工作台对各挂载位（阶段、检查器、素材库、Agent 面板、项目设置、任务）暴露的唯一上下文。
 *
 * - location：当前地址解析出的位置；改位置一律经 go()，地址是唯一来源。
 * - layout：本帧的列宽方案（先计算再绘制），挂载内容按 layout 的宽度与形态排版，不自行测量视口。
 * - openFocus()：用户明确点击通知、下一步、待处理项或 Agent 卡片时调用；压入返回点后跳到目标。
 *   后台刷新与 SSE 不得调用（不切走当前视图）。
 * - returnToOrigin()：回到最近一次 openFocus 之前的位置，并恢复登记的视图状态与滚动位置。
 */
export interface StudioContextValue {
  location: StudioLocation;
  /** 同一个时间点再次点击时也要定位；只开关面板时沿用上次请求。 */
  appLinkId?: number;
  layout: StudioLayoutPlan;
  go: (next: StudioLocation, options?: { replace?: boolean }) => void;
  openFocus: (target: FocusTarget, stage?: StudioLocation["stage"]) => void;
  openNotification: (target: FocusTarget) => void;
  canReturn: boolean;
  returnToOrigin: () => void;
  dismissReturn: () => void;
  /** 打开会话（"new" 为新会话草稿）。面板关闭时从 origin 所在的会话行形变展开。 */
  openSession: (session: string, origin?: HTMLElement | null) => void;
  /** 关闭面板并收回到原会话行，焦点回到该行；行不可见时回到会话组头。 */
  closeAgent: () => void;
}

export const StudioContext = createContext<StudioContextValue | null>(null);

export function useStudio(): StudioContextValue {
  const value = useContext(StudioContext);
  if (!value) throw new Error("useStudio 只能在新工作台内使用");
  return value;
}

/** 各阶段声明自己的列需求，列宽规划据此决定是否给检查器、素材库留列。 */
export const STUDIO_STAGE_COLUMNS = {
  script: { inspector: "always", bin: false },
  assets: { inspector: "selection", bin: false },
  shots: { inspector: "always", bin: false },
  edit: { inspector: "always", bin: true },
} as const satisfies Record<StudioLocation["stage"], { inspector: "always" | "selection"; bin: boolean }>;

/** 当前项目的广度投影（`/workspace`）；未加载或属于其他项目时为 null。 */
export function useStudioProject(): ProjectData | null {
  const { location } = useStudio();
  return useProjectsStore((s) => (s.currentProjectName === location.project ? s.currentProjectData : null));
}

/** 整个工作台唯一的会话运行时（列表、当前会话的流与动作），由壳层挂载一次。 */
export const StudioAgentContext = createContext<AssistantSessionApi | null>(null);

export function useStudioAgent(): AssistantSessionApi {
  const value = useContext(StudioAgentContext);
  if (!value) throw new Error("useStudioAgent 只能在新工作台内使用");
  return value;
}
