// Triage manifest for recorded page-level specs under `frontend/e2e/regions/`.
// Separates active non-workbench contracts (`protected`) from legacy workbench
// layout/DOM specs (`frozen-workbench`) scheduled to retire alongside the B-line rewrite.

export type RegionContractTier = "protected" | "frozen-workbench";

export const PROTECTED_CONTRACT_TAG = "@non-workbench";
export const FROZEN_WORKBENCH_TAG = "@workbench-frozen";

export interface RegionTriageEntry {
  readonly tier: RegionContractTier;
  readonly reason: string;
}

export const REGION_TRIAGE_MANIFEST = {
  // Protected contracts (16 non-workbench specs + the new Studio Glass workbench)
  "agent-access.spec.ts": {
    tier: "protected",
    reason: "外部 Agent 接入与访问令牌管理（非工作台全局设置契约）",
  },
  "agent-memory.spec.ts": {
    tier: "protected",
    reason: "全局与项目 Agent 记忆管理（独立设置路由契约）",
  },
  "asset-library.spec.ts": {
    tier: "protected",
    reason: "全局资产库浏览、编辑、删除与应用到项目契约",
  },
  "create-project.spec.ts": {
    tier: "protected",
    reason: "项目大厅新建项目向导与无障碍契约",
  },
  "endpoints.spec.ts": {
    tier: "protected",
    reason: "自定义调用端点与 ComfyUI 节点绑定配置契约",
  },
  "file-view.spec.ts": {
    tier: "protected",
    reason: "项目设置独立路由下的文件视图与项目回收站契约",
  },
  "light-theme.spec.ts": {
    tier: "protected",
    reason: "浅色主题无障碍与对比度契约（含大厅与全局设置）",
  },
  "lobby.spec.ts": {
    tier: "protected",
    reason: "项目大厅、已删除项目、归档入口与待修复卡片契约",
  },
  "login.spec.ts": {
    tier: "protected",
    reason: "登录页表单、错误提示与无障碍契约",
  },
  "market.spec.ts": {
    tier: "protected",
    reason: "市场源管理与端点条目安装契约",
  },
  "not-found.spec.ts": {
    tier: "protected",
    reason: "未知路由 404 回退页契约",
  },
  "project-settings.spec.ts": {
    tier: "protected",
    reason: "独立全屏项目设置页（基础、风格、模型、配音、记忆）契约",
  },
  "providers.spec.ts": {
    tier: "protected",
    reason: "内置与自定义供应商、密钥、模型发现与定价配置契约",
  },
  "settings-arcreel-agent.spec.ts": {
    tier: "protected",
    reason: "全局设置 ArcReel Agent 接入与并发配置契约",
  },
  "settings.spec.ts": {
    tier: "protected",
    reason: "全局设置（通用、默认模型、媒体存储、素材库、提示词模板、关于）契约",
  },
  "usage.spec.ts": {
    tier: "protected",
    reason: "全局使用记录、费用明细与 Agent 会话统计契约",
  },
  "studio-workbench.spec.ts": {
    tier: "protected",
    reason: "新工作台（Studio Glass）壳层布局矩阵、让位顺序与断点、切集只加载本集投影契约",
  },

  // Frozen legacy workbench layout/DOM specs for B-line retirement (26 specs)
  "ad-project.spec.ts": {
    tier: "frozen-workbench",
    reason: "绑定旧工作台广告项目概览、故事设定与商品画布 DOM（待 B 线重写同步退场）",
  },
  "agent-composer.spec.ts": {
    tier: "frozen-workbench",
    reason: "绑定旧工作台 Agent 副手抽屉输入区布局（待 B 线重写同步退场）",
  },
  "agent-messages.spec.ts": {
    tier: "frozen-workbench",
    reason: "绑定旧工作台 Agent 副手消息区布局（待 B 线重写同步退场）",
  },
  "agent-session-projection.spec.ts": {
    tier: "frozen-workbench",
    reason: "绑定旧工作台 Agent 会话投影抽屉 DOM（待 B 线重写同步退场）",
  },
  "agent-work-rows.spec.ts": {
    tier: "frozen-workbench",
    reason: "绑定旧工作台 Agent 工序行与抽屉 DOM（待 B 线重写同步退场）",
  },
  "asset-editor.spec.ts": {
    tier: "frozen-workbench",
    reason: "绑定旧项目工作台内资产详情 Sheet 布局（待 B 线重写同步退场）",
  },
  "asset-gallery.spec.ts": {
    tier: "frozen-workbench",
    reason: "绑定旧项目工作台资产画廊与 Agent 覆盖层布局（待 B 线重写同步退场）",
  },
  "auto-textarea.spec.ts": {
    tier: "frozen-workbench",
    reason: "绑定旧集页分镜编辑器自动撑高文本框布局（待 B 线重写同步退场）",
  },
  "edit-view.spec.ts": {
    tier: "frozen-workbench",
    reason: "绑定旧剪辑视图 EditTimeline 布局与 DOM（待 B 线重写同步退场）",
  },
  "end-frame-picker.spec.ts": {
    tier: "frozen-workbench",
    reason: "绑定旧集页分镜尾帧选图器 DOM（待 B 线重写同步退场）",
  },
  "episode-page.spec.ts": {
    tier: "frozen-workbench",
    reason: "绑定旧集页页头与视口布局契约（待 B 线重写同步退场）",
  },
  "episodes.spec.ts": {
    tier: "frozen-workbench",
    reason: "绑定旧工作台分集列表视图布局（待 B 线重写同步退场）",
  },
  "export.spec.ts": {
    tier: "frozen-workbench",
    reason: "绑定旧工作台集页顶栏触发的导出对话框路径（大厅导出由 lobby.spec.ts 保护）",
  },
  "grid-canvas.spec.ts": {
    tier: "frozen-workbench",
    reason: "绑定旧多宫格分镜画布布局与 DOM（待 B 线重写同步退场）",
  },
  "long-text-progress.spec.ts": {
    tier: "frozen-workbench",
    reason: "绑定旧工作台长文本进度条与 WorkflowPanel DOM（待 B 线重写同步退场）",
  },
  "onboarding.spec.ts": {
    tier: "frozen-workbench",
    reason: "默认冻结演示工作台/Agent 引导步（纯大厅无障碍与键盘焦点场景在 spec 内显式覆写为 @non-workbench 保护）",
  },
  "overlays.spec.ts": {
    tier: "frozen-workbench",
    reason: "绑定旧工作台集页侧栏菜单与顶栏导出诊断弹层（待 B 线重写同步退场）",
  },
  "overview.spec.ts": {
    tier: "frozen-workbench",
    reason: "绑定旧工作台项目概览页布局（待 B 线重写同步退场）",
  },
  "project-status-bar.spec.ts": {
    tier: "frozen-workbench",
    reason: "绑定旧顶栏状态条 ProjectStatusBar 与 WorkflowPanel DOM（待 B 线重写同步退场）",
  },
  "reference-editor-alignment.spec.ts": {
    tier: "frozen-workbench",
    reason: "绑定旧参考视频文稿编辑器 ReferenceVideoCanvas DOM（待 B 线重写同步退场）",
  },
  "reference-workbench.spec.ts": {
    tier: "frozen-workbench",
    reason: "绑定旧参考视频工作台 ReferenceVideoCanvas 与视口契约（待 B 线重写同步退场）",
  },
  "script-plan-start.spec.ts": {
    tier: "frozen-workbench",
    reason: "绑定旧脚本规划起步态与 ScriptReviewGate DOM（待 B 线重写同步退场）",
  },
  "shared-components.spec.ts": {
    tier: "frozen-workbench",
    reason: "绑定旧集页确认阻断项、新增资产与集页对话框 DOM（待 B 线重写同步退场）",
  },
  "shot-detail.spec.ts": {
    tier: "frozen-workbench",
    reason: "绑定旧分镜详情 ShotDetail 布局与视口契约（待 B 线重写同步退场）",
  },
  "workspace-header.spec.ts": {
    tier: "frozen-workbench",
    reason: "绑定旧工作区顶栏 GlobalHeader 布局与路由 DOM（待 B 线重写同步退场）",
  },
  "workspace-shell.spec.ts": {
    tier: "frozen-workbench",
    reason: "绑定旧项目工作区外壳 StudioLayout 拖拽与视口契约（待 B 线重写同步退场）",
  },
} as const satisfies Record<string, RegionTriageEntry>;

export type RegionSpecFile = keyof typeof REGION_TRIAGE_MANIFEST;

export function regionContractTag(tier: RegionContractTier): string {
  return tier === "protected" ? PROTECTED_CONTRACT_TAG : FROZEN_WORKBENCH_TAG;
}

export function regionSpecTier(specFile: RegionSpecFile): RegionContractTier {
  return REGION_TRIAGE_MANIFEST[specFile].tier;
}
