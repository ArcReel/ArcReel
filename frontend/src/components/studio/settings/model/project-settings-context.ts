import type { CustomProviderInfo, NarrationDefaultsResponse, ProviderInfo } from "@/types";
import type { GlobalModelDefaults } from "./project-settings-form";

/** 项目设置表单需要的实例级配置：全局默认模型、可选供应商与配音默认值。与具体项目无关。 */
export interface ProjectSettingsContext {
  globals: GlobalModelDefaults;
  globalGenerateAudio: boolean;
  options: {
    videoBackends: string[];
    imageBackends: string[];
    audioBackends: string[];
    providerNames?: Record<string, string>;
    modelNames?: Record<string, string>;
  };
  providers: ProviderInfo[];
  customProviders: CustomProviderInfo[];
  narrationDefaults: NarrationDefaultsResponse | null;
}

let settings: { sessionVersion: number; context: ProjectSettingsContext } | null = null;

export function cachedProjectSettingsContext(sessionVersion: number) {
  return settings?.sessionVersion === sessionVersion ? settings.context : null;
}

export function cacheProjectSettingsContext(sessionVersion: number, context: ProjectSettingsContext) {
  settings = { sessionVersion, context };
}

export function clearProjectSettingsContextCache() {
  settings = null;
}
