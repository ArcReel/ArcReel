import type { TFunction } from "i18next";
import { API } from "@/api";
import type {
  CustomProviderInfo,
  EndpointConstraints,
  MediaType,
  ProviderInfo,
  SponsorPreset,
  VideoAudioControl,
  VideoRoute,
  VoiceConsistencyTier,
} from "@/types";

const CUSTOM_PREFIX = "custom-";

// 在筛选前确定重名，编号前置，窄栏截断长名称时仍能辨认方案。
export function createProviderLabel(names: string[]) {
  const counts = new Map<string, number>();
  for (const name of names) counts.set(name, (counts.get(name) ?? 0) + 1);
  return (id: string, name: string) => {
    if ((counts.get(name) ?? 0) < 2) return name;
    const identifier = id.startsWith(CUSTOM_PREFIX) ? id.slice(CUSTOM_PREFIX.length) : id;
    return `#${identifier} ${name}`;
  };
}

export interface ProviderList {
  providers: ProviderInfo[];
  sponsors: SponsorPreset[];
}

export async function getProviderList(options: { signal?: AbortSignal } = {}): Promise<ProviderList> {
  const res = await API.getProviders(options);
  return { providers: res.providers, sponsors: res.sponsors ?? [] };
}

export async function getProviderModels(options: { signal?: AbortSignal } = {}): Promise<ProviderInfo[]> {
  return (await getProviderList(options)).providers;
}

export async function getCustomProviderModels(options: { signal?: AbortSignal } = {}): Promise<CustomProviderInfo[]> {
  const res = await API.listCustomProviders(options);
  return res.providers;
}


export interface CatalogDisplayNames {
  providerNames: Record<string, string>;
  modelNames: Record<string, string>;
}

export function catalogDisplayNames(
  providers: ProviderInfo[],
  customProviders: CustomProviderInfo[] = [],
): CatalogDisplayNames {
  const providerNames: Record<string, string> = {};
  const modelNames: Record<string, string> = {};
  for (const provider of providers) {
    providerNames[provider.id] = provider.display_name;
    for (const [modelId, model] of Object.entries(provider.models ?? {})) {
      modelNames[`${provider.id}/${modelId}`] = model.display_name;
    }
  }
  for (const provider of customProviders) {
    const providerId = `${CUSTOM_PREFIX}${provider.id}`;
    providerNames[providerId] = provider.display_name;
    for (const model of provider.models ?? []) {
      modelNames[`${providerId}/${model.model_id}`] = model.display_name;
    }
  }
  return { providerNames, modelNames };
}

function lookupModel(
  providers: ProviderInfo[],
  backend: string,
  customProviders: CustomProviderInfo[] | undefined,
  customIdMatch: "numeric" | "exact" = "numeric",
) {
  const slash = backend.indexOf("/");
  if (slash === -1) return { isCustom: false, model: undefined } as const;
  const providerId = backend.slice(0, slash);
  const modelId = backend.slice(slash + 1);

  if (customProviders && providerId.startsWith(CUSTOM_PREFIX)) {
    // Audio declarations require the exact provider ID. Other lookups parse the numeric prefix.
    const id = providerId.slice(CUSTOM_PREFIX.length);
    const numericId = parseInt(id, 10);
    const provider = customIdMatch === "exact"
      ? customProviders.find((p) => String(p.id) === id)
      : customProviders.find((p) => p.id === numericId);
    const model = provider?.models?.find((m) => m.model_id === modelId);
    return { isCustom: true, model } as const;
  }

  const provider = providers.find((p) => p.id === providerId);
  return { isCustom: false, model: provider?.models?.[modelId] } as const;
}

export function lookupSupportedDurations(
  providers: ProviderInfo[],
  videoBackend: string,
  customProviders?: CustomProviderInfo[],
): number[] | undefined {
  const { isCustom, model } = lookupModel(providers, videoBackend, customProviders);
  const durations = isCustom ? model?.capability_overrides?.durations : model?.supported_durations;
  return durations?.length ? durations : undefined;
}

export function catalogDurations(
  providers: ProviderInfo[],
  customProviders: CustomProviderInfo[],
  videoBackend: string,
): number[] | null {
  if (!videoBackend) return null;
  const raw = lookupSupportedDurations(providers, videoBackend, customProviders);
  return raw?.length ? [...raw].sort((a, b) => a - b) : null;
}

export interface CatalogVideoAudio {
  hasAudioTrack: boolean;
  voiceConsistency: VoiceConsistencyTier;
}

export function lookupCatalogVideoAudio(
  providers: ProviderInfo[],
  videoBackend: string,
  customProviders: CustomProviderInfo[] = [],
): CatalogVideoAudio | null {
  const { model } = lookupModel(providers, videoBackend, customProviders, "exact");
  if (!model?.audio_track || !model.voice_consistency) return null;
  return { hasAudioTrack: model.audio_track !== "always_off", voiceConsistency: model.voice_consistency };
}

export function lookupVideoAudioControl(
  providers: ProviderInfo[],
  videoBackend: string,
  route: VideoRoute,
  customProviders: CustomProviderInfo[] = [],
): VideoAudioControl | null {
  const { model } = lookupModel(providers, videoBackend, customProviders, "exact");
  return (route === "r2v" ? model?.reference_route_audio_track : model?.audio_track) ?? null;
}

export const IMAGE_STANDARD_RESOLUTIONS = ["1K", "2K", "4K"];
export const VIDEO_STANDARD_RESOLUTIONS = ["480p", "720p", "1080p", "4K"];

export function lookupResolutions(
  providers: ProviderInfo[],
  backend: string,
  customProviders?: CustomProviderInfo[],
  endpointToMediaType?: Record<string, MediaType>,
): { options: string[]; isCustom: boolean; isKnown: boolean } {
  const { isCustom, model } = lookupModel(providers, backend, customProviders);
  if (!model) return { options: [], isCustom, isKnown: false };
  if (!isCustom) return { options: model.resolutions ?? [], isCustom, isKnown: true };

  const media = endpointToMediaType?.[model.endpoint];
  const options =
    media === "image"
      ? IMAGE_STANDARD_RESOLUTIONS
      : media === "video"
        ? VIDEO_STANDARD_RESOLUTIONS
        : [];
  return { options, isCustom, isKnown: true };
}

export function lookupQualities(
  providers: ProviderInfo[],
  backend: string,
  customProviders?: CustomProviderInfo[],
): string[] {
  return lookupModel(providers, backend, customProviders ?? []).model?.qualities ?? [];
}

export function lookupEndpointConstraints(
  backend: string,
  customProviders: CustomProviderInfo[] | undefined,
  endpointConstraints: Record<string, EndpointConstraints>,
): EndpointConstraints | undefined {
  const { isCustom, model } = lookupModel([], backend, customProviders);
  return isCustom && model ? endpointConstraints[model.endpoint] : undefined;
}

export function resolutionPlaceholder(
  constraints: EndpointConstraints | undefined,
  t: TFunction,
): string {
  const native = constraints?.nativeResolution;
  if (native) return t("resolution_native_placeholder", { value: native });
  if (constraints?.sizeFixed) return t("resolution_endpoint_fixed_placeholder");
  return t("resolution_default_placeholder");
}
