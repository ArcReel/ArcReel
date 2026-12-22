export const ROUTE_APP = "/app";
export const ROUTE_APP_PROJECTS = "/app/projects";
export const ROUTE_APP_SETTINGS = "/app/settings";
export const ROUTE_APP_ASSETS = "/app/assets";
export const ROUTE_APP_STUDIO = "/app/studio";
export const MEMORY_FILE_PARAM = "file";

/** 设置深链的目的地。parseSettingsSection 兼容旧地址，settingsPageOf 解析所属页面。 */
export const SETTINGS_SECTIONS = [
  "general",
  "storage",
  "media-storage",
  "deleted-projects",
  "diagnostics",
  "appearance",
  "providers",
  "default-models",
  "asset-library",
  "endpoints",
  "market",
  "arcreel-agent",
  "agent-harness",
  "agent-tools-memory",
  "mcp-servers",
  "agent-memory",
  "agent-skills",
  "external-agent",
  "access-tokens",
  "usage",
  "about",
] as const;
export type SettingsSection = (typeof SETTINGS_SECTIONS)[number];

export const SETTINGS_PAGES = ["providers", "agent", "market", "usage", "general", "storage", "about"] as const;
export type SettingsPage = (typeof SETTINGS_PAGES)[number];

const SETTINGS_SECTION_PAGE: Record<SettingsSection, SettingsPage> = {
  general: "general",
  "media-storage": "storage",
  "deleted-projects": "storage",
  diagnostics: "about",
  storage: "storage",
  appearance: "general",
  providers: "providers",
  "default-models": "providers",
  "asset-library": "providers",
  endpoints: "providers",
  market: "market",
  "arcreel-agent": "agent",
  "agent-harness": "agent",
  "agent-tools-memory": "agent",
  "mcp-servers": "agent",
  "agent-memory": "agent",
  "agent-skills": "agent",
  "external-agent": "agent",
  "access-tokens": "agent",
  usage: "usage",
  about: "about",
};

export function settingsPageOf(section: SettingsSection): SettingsPage {
  return SETTINGS_SECTION_PAGE[section];
}

export function parseSettingsSection(search: string): SettingsSection {
  const params = new URLSearchParams(search);
  const value = params.get("section");
  if ((value === "general" || value === "storage") && params.get("focus") === "deleted-projects") return "deleted-projects";
  if (value === "diagnostics" || params.get("tab") === "diagnostics" || params.get("focus") === "diagnostics") return "about";
  if (value === "storage") return "media-storage";
  if (value === "agent-tools-memory") return "mcp-servers";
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

export function marketSettingsPath(tab: MarketTab = "browse", options: { type?: "endpoint" | "skill"; media?: string | null } = {}): string {
  const params: Record<string, string> = tab === "browse" ? {} : { tab };
  const media = parseMarketMedia(options.media);
  if (options.type) params.type = options.type;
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

export const PROJECT_SETTINGS_TABS = ["basics", "style", "models", "voice", "memory", "skills", "files"] as const;
export type ProjectSettingsTab = (typeof PROJECT_SETTINGS_TABS)[number];
