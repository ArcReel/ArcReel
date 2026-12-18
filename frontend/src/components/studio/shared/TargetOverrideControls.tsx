import { mediaModelLabel } from "./useMediaModelConfig";
import { StudioSelect } from "./StudioSelect";
import { createContext, useContext, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { ProviderModelSelect } from "@/components/shared/model-config/ProviderModelSelect";
import { Button } from "@/components/ui/button";
import { useProviderCatalog } from "@/hooks/useProviderCatalog";
import type { ProjectData, SystemConfigOptions } from "@/types";
import { lookupResolutions } from "@/utils/providers/provider-models";

const CatalogContext = createContext<ReturnType<typeof useProviderCatalog> | null>(null);

export function TargetCatalog({ children }: { children: ReactNode }) {
  const { i18n } = useTranslation();
  const catalog = useProviderCatalog(i18n.language);
  return <CatalogContext.Provider value={catalog}>{children}</CatalogContext.Provider>;
}

type Overrides = Partial<Record<"image_model" | "video_model" | "image_resolution" | "video_resolution", string | null>>;

export function TargetOverrideControls({ media, options, project, defaultModel, value, patch, disabled }: {
  media: "image" | "video"; options: SystemConfigOptions; project?: ProjectData | null;
  defaultModel: string; value: Overrides; patch: (fields: Overrides) => void; disabled: boolean;
}) {
  const { t } = useTranslation("dashboard");
  const { providers, customProviders, error, reload } = useContext(CatalogContext)!;
  const field = `${media}_model` as const;
  const size = `${media}_resolution` as const;
  const model = value[field] || defaultModel;
  const id = model.slice(model.indexOf("/") + 1);
  const custom = customProviders.find(p => model.startsWith(`custom-${p.id}/`))?.models.find(m => m.model_id === id);
  const optionsForModel = custom?.resolutions ?? custom?.capability_overrides?.resolutions ??
    lookupResolutions(providers, model, customProviders).options;
  const resolutions = optionsForModel.filter((r, i, all) =>
    r.trim() && all.findIndex(item => item.toLowerCase() === r.toLowerCase()) === i);
  const inherited = project?.model_settings?.[model]?.resolution ||
    (media === "video" ? project?.video_model_settings?.[id]?.resolution : null) || custom?.resolution;
  const selected = value[size];
  const valid = !selected || resolutions.some(r => r.toLowerCase() === selected.toLowerCase());
  const follow = t("target_follow");
  return <fieldset disabled={disabled} className="flex min-w-0 flex-wrap items-center gap-1.5">
    <ProviderModelSelect className="model-chip w-auto max-w-full min-w-0"
      aria-label={t(media === "video" ? "shots_video_model" : "shots_image_model")}
      value={value[field] ?? ""} options={options[`${media}_backends`]}
      providerNames={options.provider_names ?? {}} modelNames={options.model_names}
      compactTrigger={!!value[field]} allowDefault={!!defaultModel || !!value[field]}
      defaultLabel={follow} defaultHint={mediaModelLabel(defaultModel, options) || undefined} fallbackValue={defaultModel || undefined}
      fallbackLabel={follow} placeholder={t(media === "video" ? "shots_select_video_model" : "shots_select_image_model")}
      onChange={next => {
        if (next !== (value[field] ?? "")) patch({ [field]: next || null, ...(selected ? { [size]: null } : {}) });
      }} />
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
