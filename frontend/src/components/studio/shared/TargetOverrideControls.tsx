import { mediaModelLabel } from "./useMediaModelConfig";
import { StudioSelect } from "./StudioSelect";
import { createContext, useContext, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { ProviderModelSelect } from "@/components/shared/model-config/ProviderModelSelect";
import { Button } from "@/components/ui/button";
import { useProviderCatalog } from "@/hooks/useProviderCatalog";
import type { ModelCapabilities } from "@/hooks/useModelCapabilities";
import type { ProjectData, SystemConfigOptions } from "@/types";
import { lookupResolutions } from "@/utils/providers/provider-models";

const CatalogContext = createContext<ReturnType<typeof useProviderCatalog> | null>(null);

export function TargetCatalog({ children }: { children: ReactNode }) {
  const { i18n } = useTranslation();
  const catalog = useProviderCatalog(i18n.language);
  return <CatalogContext.Provider value={catalog}>{children}</CatalogContext.Provider>;
}

type Overrides = Partial<Record<"image_model" | "video_model" | "image_resolution" | "video_resolution", string | null>>;

function modelResolutions(catalog: ReturnType<typeof useProviderCatalog>, media: "image" | "video", model: string, project?: ProjectData | null) {
  if (!model) return { resolutions: [], inherited: undefined };
  const { providers, customProviders } = catalog;
  const id = model.slice(model.indexOf("/") + 1);
  const custom = customProviders.find(p => model.startsWith(`custom-${p.id}/`))?.models.find(m => m.model_id === id);
  const optionsForModel = custom?.resolutions ?? custom?.capability_overrides?.resolutions ??
    lookupResolutions(providers, model, customProviders).options;
  const resolutions = optionsForModel.filter((r, i, all) =>
    r.trim() && all.findIndex(item => item.toLowerCase() === r.toLowerCase()) === i);
  const inherited = project?.model_settings?.[model]?.resolution ||
    (media === "video" ? project?.video_model_settings?.[id]?.resolution : null) || custom?.resolution;
  return { resolutions, inherited };
}

type OutputMode = "draft" | "final";

export function useVideoOutput({ caps, project, model, selected, mode }: {
  caps: ModelCapabilities;
  project?: ProjectData | null;
  model: string;
  selected?: string | null;
  mode: OutputMode;
}) {
  const catalog = useContext(CatalogContext)!;
  const draftCaps = caps.draft;
  if (!draftCaps?.supported) return undefined;
  const { resolutions, inherited } = modelResolutions(catalog, "video", model, project);
  const draft = draftCaps.draft_resolutions[0];
  const byResolution = draftCaps.trigger === "resolution";
  const fallback = [selected, inherited, caps.resolvedResolution, ...draftCaps.upgrade_resolutions]
    .filter((res): res is string => !!res);
  const finals = (resolutions.length ? resolutions : [...new Set(fallback)]).filter(res =>
    !byResolution || !draftCaps.draft_resolutions.some(r => r.toLowerCase() === res.toLowerCase()));
  const find = (res?: string | null) => finals.find(r => r.toLowerCase() === res?.toLowerCase());
  // 有镜头覆盖时，能力接口解析的是镜头尺寸，不能用作项目默认值。
  const projectRes = inherited || (!selected ? caps.resolvedResolution : null);
  const projectFinal = find(projectRes);
  const follow = projectFinal ?? (byResolution || projectRes ? finals[0] : undefined);
  const fixed = find(selected);
  // 仅请求覆盖，不把样片尺寸写回镜头。分辨率触发的模型不能把项目样片尺寸当正片提交。
  const override = byResolution || (selected && !fixed) || (projectRes && !projectFinal);
  const resolution = mode === "draft" ? draft : override ? fixed ?? follow : undefined;
  return { mode, draft, finals, follow, fixed, resolution };
}

type TargetProps = {
  media: "image" | "video"; options: SystemConfigOptions; project?: ProjectData | null;
  defaultModel: string; value: Overrides; patch: (fields: Overrides) => void; disabled: boolean;
};

export function useTargetSettings({ media, options, project, defaultModel, value, patch }: Omit<TargetProps, "options" | "disabled"> & {
  options?: SystemConfigOptions | null;
}) {
  const { t } = useTranslation("dashboard");
  const catalog = useContext(CatalogContext)!;
  const { error, reload } = catalog;
  const field = `${media}_model` as const;
  const size = `${media}_resolution` as const;
  const model = value[field] || defaultModel;
  const { resolutions, inherited } = modelResolutions(catalog, media, model, project);
  const selected = value[size];
  const follow = t("target_follow");
  const picker = options && <ProviderModelSelect className="model-chip w-auto max-w-full min-w-0"
    aria-label={t(media === "video" ? "shots_video_model" : "shots_image_model")}
    value={value[field] ?? ""} options={options[`${media}_backends`]}
    providerNames={options.provider_names ?? {}} modelNames={options.model_names}
    compactTrigger={!!value[field]} allowDefault={!!defaultModel || !!value[field]}
    defaultLabel={follow} defaultHint={mediaModelLabel(defaultModel, options) || undefined} fallbackValue={defaultModel || undefined}
    fallbackLabel={follow} placeholder={t(media === "video" ? "shots_select_video_model" : "shots_select_image_model")}
    onChange={next => {
      if (next !== (value[field] ?? "")) patch({ [field]: next || null, ...(selected ? { [size]: null } : {}) });
    }} />;
  return { model, resolutions, inherited, selected, picker, error, reload, field, size, follow };
}

export function TargetOverrideControls(props: TargetProps) {
  const { t } = useTranslation("dashboard");
  const { disabled, value, patch } = props;
  const { resolutions, inherited, selected, picker, error, reload, field, size, follow } = useTargetSettings(props);
  const valid = !selected || resolutions.some(r => r.toLowerCase() === selected.toLowerCase());
  return <fieldset disabled={disabled} className="flex min-w-0 flex-wrap items-center gap-1.5">
    {picker}
    {resolutions.length > 1 ? <StudioSelect label={t("mat_resolution")}
      className="data-[size=default]:h-7" disabled={disabled}
      value={resolutions.find(r => r.toLowerCase() === selected?.toLowerCase()) ?? selected ?? ""}
      onChange={next => patch({ [size]: next || null })}
      options={[
        { value: "", label: [follow, inherited].filter(Boolean).join(" · ") },
        ...(!valid && selected ? [{ value: selected, label: selected, disabled: true }] : []),
        ...resolutions.map(r => ({ value: r, label: r })),
      ]} /> : (
        <>
          {(resolutions[0] ?? selected ?? inherited) && (
            <span className="text-xs text-muted-foreground">{resolutions[0] ?? selected ?? inherited}</span>
          )}
          {error && !resolutions.length && (
            <span className="inline-flex items-center gap-1 text-xs text-destructive" role="alert">
              <span>{error}</span>
              <Button type="button" variant="ghost" size="xs" onClick={reload}>{t("common:retry")}</Button>
            </span>
          )}
        </>
      )}
    {selected && resolutions.length > 0 && !valid && <span role="alert" className="text-xs text-destructive">{t("mat_incompatible")} · {selected}</span>}
    {(value[field] || selected) && <Button type="button" size="xs" variant="ghost"
      onClick={() => patch({ [field]: null, [size]: null })}>{t("target_reset")}</Button>}
  </fieldset>;
}
