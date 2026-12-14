
export const ROUTE_APP = "/app";
export const ROUTE_APP_PROJECTS = "/app/projects";
export const ROUTE_APP_SETTINGS = "/app/settings";
export const ROUTE_APP_ASSETS = "/app/assets";
/** Studio Glass 主题与品牌 token 的独立预览页；新工作台接入前用于切换与演示，不进入导航。 */
export const ROUTE_APP_STUDIO_GLASS = "/app/studio-glass";
/** 新工作台（Studio Glass）根路由：大厅挂载位；项目工作台在其下，路径解析见 components/studio/studio-location.ts。 */
export const ROUTE_APP_STUDIO = "/app/studio";

/**
 * 设置深链的目的地（`?section=`）。全局设置只有六页（SETTINGS_PAGES），供应商与 Agent 两页内含多个分区，
 * 通用页内的 media-storage、deleted-projects 是页内锚点；旧链接按 settingsPageOf() 落到所属页。
 */
export const SETTINGS_SECTIONS = [
  "general",
  "media-storage",
  "deleted-projects",
  "appearance",
  "providers",
  "default-models",
  "asset-library",
  "endpoints",
  "market",
  "arcreel-agent",
  "mcp-servers",
  "agent-memory",
  "external-agent",
  "access-tokens",
  "usage",
  "about",
] as const;
export type SettingsSection = (typeof SETTINGS_SECTIONS)[number];

export const SETTINGS_PAGES = ["general", "appearance", "providers", "agent", "usage", "about"] as const;
export type SettingsPage = (typeof SETTINGS_PAGES)[number];

const SETTINGS_SECTION_PAGE: Record<SettingsSection, SettingsPage> = {
  general: "general",
  "media-storage": "general",
  "deleted-projects": "general",
  appearance: "appearance",
  providers: "providers",
  "default-models": "providers",
  "asset-library": "providers",
  endpoints: "providers",
  market: "providers",
  "arcreel-agent": "agent",
  "mcp-servers": "agent",
  "agent-memory": "agent",
  "external-agent": "agent",
  "access-tokens": "agent",
  usage: "usage",
  about: "about",
};

export function settingsPageOf(section: SettingsSection): SettingsPage {
  return SETTINGS_SECTION_PAGE[section];
}

export function parseSettingsSection(search: string): SettingsSection {
  const value = new URLSearchParams(search).get("section");
  return SETTINGS_SECTIONS.find((section) => section === value) ?? "general";
}

export function settingsSectionPath(section: SettingsSection, params: Record<string, string> = {}): string {
  return `${ROUTE_APP_SETTINGS}?${new URLSearchParams({ section, ...params }).toString()}`;
}

export type MarketTab = "browse" | "shared" | "settings";

export const MARKET_MEDIA_TYPES = ["image", "video"] as const;
export type MarketMediaType = (typeof MARKET_MEDIA_TYPES)[number];

export function parseMarketMedia(value: string | null | undefined): MarketMediaType | null {
  return MARKET_MEDIA_TYPES.find((media) => media === value) ?? null;
}

export function marketSettingsPath(tab: MarketTab = "browse", options: { media?: string | null } = {}): string {
  const params: Record<string, string> = tab === "browse" ? {} : { tab };
  const media = parseMarketMedia(options.media);
  if (media) params.media = media;
  return settingsSectionPath("market", params);
}

export type ProviderTarget =
  | { preset: string; model?: string }
  | { custom: number; model?: string }
  | { newCustom: { endpoint?: string; baseUrl?: string } };

export function providerSettingsPath(target: ProviderTarget): string {
  if ("preset" in target) {
    const params: Record<string, string> = { provider: target.preset };
    if (target.model) params.model = target.model;
    return settingsSectionPath("providers", params);
  }
  if ("custom" in target) {
    const params: Record<string, string> = { custom: String(target.custom) };
    if (target.model) params.model = target.model;
    return settingsSectionPath("providers", params);
  }
  const params: Record<string, string> = { custom: "new" };
  if (target.newCustom.endpoint) params.endpoint = target.newCustom.endpoint;
  if (target.newCustom.baseUrl) params.base_url = target.newCustom.baseUrl;
  return settingsSectionPath("providers", params);
}

export function endpointSettingsPath(endpointKey?: string, options: { fromCustomProvider?: number } = {}): string {
  const params: Record<string, string> = {};
  if (endpointKey) params.endpoint = endpointKey;
  if (options.fromCustomProvider !== undefined) params.from = String(options.fromCustomProvider);
  return settingsSectionPath("endpoints", params);
}

export const APP_TOP_LEVEL_ROUTES = [ROUTE_APP, ROUTE_APP_PROJECTS, ROUTE_APP_SETTINGS, ROUTE_APP_ASSETS] as const;

export const WORKSPACE_ROUTE_SETTINGS = "settings";

export const PROJECT_SETTINGS_TABS = ["basics", "style", "models", "voice", "memory", "mcp", "files"] as const;
export type ProjectSettingsTab = (typeof PROJECT_SETTINGS_TABS)[number];

const PROJECT_SETTINGS_TAB_ALIASES = new Map<string, ProjectSettingsTab>([["agent", "memory"]]);

export function parseProjectSettingsTab(search: string): ProjectSettingsTab {
  const value = new URLSearchParams(search).get("tab") ?? "";
  return PROJECT_SETTINGS_TABS.find((tab) => tab === value) ?? PROJECT_SETTINGS_TAB_ALIASES.get(value) ?? "basics";
}

export function projectSettingsPath(
  projectName: string,
  tab?: ProjectSettingsTab,
  params: Record<string, string> = {},
): string {
  const path = `${ROUTE_APP_PROJECTS}/${encodeURIComponent(projectName)}/${WORKSPACE_ROUTE_SETTINGS}`;
  const query = new URLSearchParams({ ...(tab ? { tab } : {}), ...params }).toString();
  return query ? `${path}?${query}` : path;
}

export function projectWorkspacePath(projectName: string, subpath = ""): string {
  return `${ROUTE_APP_PROJECTS}/${encodeURIComponent(projectName)}${subpath === "/" ? "" : subpath}`;
}

export const WORKSPACE_ROUTE_CHARACTERS = "characters";
export const WORKSPACE_ROUTE_SCENES = "scenes";
export const WORKSPACE_ROUTE_PROPS = "props";
export const WORKSPACE_ROUTE_PRODUCTS = "products";
export const WORKSPACE_ROUTE_EPISODES = "episodes";
export const WORKSPACE_ROUTE_FILES = "files";

export const EPISODE_VIEW_PARAM = "view";
export const EPISODE_VIEW_EDIT = "edit";
export const EPISODE_VIEW_TIMELINE_PARAM = "tl";

export function episodeEditViewPath(episode: number, timelineId?: string): string {
  const query = new URLSearchParams({ [EPISODE_VIEW_PARAM]: EPISODE_VIEW_EDIT });
  if (timelineId) query.set(EPISODE_VIEW_TIMELINE_PARAM, timelineId);
  return `/${WORKSPACE_ROUTE_EPISODES}/${episode}?${query.toString()}`;
}

const WORKSPACE_STATIC_LEAF_ROUTES = [
  WORKSPACE_ROUTE_SETTINGS,
  WORKSPACE_ROUTE_EPISODES,
  WORKSPACE_ROUTE_CHARACTERS,
  WORKSPACE_ROUTE_SCENES,
  WORKSPACE_ROUTE_PROPS,
  WORKSPACE_ROUTE_PRODUCTS,
  WORKSPACE_ROUTE_FILES,
] as const;

/**
 * `/app/projects/:projectName` 下真正有路由承接的子路径——`.../settings`
 * 是 router.tsx 里独立注册的 `ProjectSettingsPage` 全屏路由；其余是
 * `StudioCanvasRouter`（nest 路由）内层 `<Switch>` 实际注册的路由集合。
 * 内层 `<Switch>` 的兜底路由在画布内显示空状态；新手引导据此判断地址是否落在主界面内，
 * 未注册的子路径不算。
 * wouter 底层 regexparam 编译路由时带 `i` 标志（大小写不敏感），这里同步加
 * 上 `i`，否则大小写变体的合法路径会被本模式误判为未注册子路径。
 */
export const APP_PROJECT_WORKSPACE_PATTERN = new RegExp(
  `^${ROUTE_APP_PROJECTS}/[^/]+(/(?:${WORKSPACE_STATIC_LEAF_ROUTES.join("|")}|${WORKSPACE_ROUTE_EPISODES}/[^/]+))?$`,
  "i",
);
