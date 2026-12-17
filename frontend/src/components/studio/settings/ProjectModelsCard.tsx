import { useMemo, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { RotateCcw } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { TabHeader } from "./SettingsBlock";
import { InlineWarning } from "@/components/shared/InlineWarning";
import {
  durationOutOfRangeReason,
  type ModelCapabilities,
} from "@/hooks/useModelCapabilities";
import {
  catalogDurations,
  lookupEndpointConstraints,
  lookupQualities,
  lookupResolutions,
  lookupVideoAudioControl,
  resolutionPlaceholder,
} from "@/utils/providers/provider-models";
import { isContinuousIntegerRange } from "@/utils/duration_format";
import { ResolutionPicker } from "@/components/shared/model-config/ResolutionPicker";
import { LayeredModelFields, useGenerationTypeBucketLabels, type LayeredSubField } from "@/components/shared/model-config/LayeredModelFields";
import { degradeSubFieldsToSaved, effectiveModel, executingImageModel, executingVideoModel } from "@/components/shared/model-config/model-layers";
import { TextTierFields } from "@/components/shared/model-config/TextTierFields";
import {
  CHANNEL_MODEL_FIELDS,
  channelOverridden,
  countModelOverrides,
  type ModelChannel,
  type ModelConfigValue,
} from "./model/model-overrides";
import { videoOptionMetaRenderer } from "@/components/shared/model-config/video-option-meta";
import { VideoModelSpecBar } from "@/components/shared/model-config/VideoModelSpecBar";
import { useEndpointCatalogStore } from "@/stores/endpoint-catalog-store";
import type { ProviderInfo } from "@/types/providers/provider";
import type { CustomProviderInfo } from "@/types/providers/custom-provider";
import type { AutoBackendsResponse, ModelCandidatesResponse } from "@/types/system/system";

const EMPTY_CUSTOM_PROVIDERS: CustomProviderInfo[] = [];

export type { ModelConfigValue };

export interface ProjectModelsCardProps {
  value: ModelConfigValue;
  onChange: (next: ModelConfigValue) => void;
  capabilities: ModelCapabilities;
  i2vError: string | null;
  options: {
    videoBackends: string[];
    imageBackends: string[];
    textBackends: string[];
    providerNames: Record<string, string>;
    modelNames?: Record<string, string>;
  };
  candidates?: ModelCandidatesResponse | null;
  candidatesError?: { onRetry: () => void; retrying?: boolean };
  providers: ProviderInfo[];
  customProviders?: CustomProviderInfo[];
  globalDefaults: {
    video: string;
    videoI2V: string;
    videoR2V: string;
    image: string;
    imageT2I: string;
    imageI2I: string;
    textDefault: string;
    textSimple: string;
    textComplex: string;
    textReasoningSimple?: string;
    textReasoningComplex?: string;
    auto?: AutoBackendsResponse | null;
  };
  videoGenerateAudio?: boolean | null;
  globalVideoGenerateAudio?: boolean;
  onVideoGenerateAudioChange?: (next: boolean | null) => void;
  usesReferenceImages?: boolean;
  showDuration?: boolean;
}

function ChannelCard({ title, source, children }: { title: string; source?: ReactNode; children: ReactNode }) {
  return (
    <section className="surface-island flex flex-col gap-4 p-5">
      <div className="flex min-w-0 items-center justify-between gap-3">
        <h3 className="shrink-0 text-sm font-medium">{title}</h3>
        {source}
      </div>
      {children}
    </section>
  );
}

function FieldTitle({ children }: { children: React.ReactNode }) {
  return <div className="text-xs font-medium text-muted-foreground">{children}</div>;
}

export function ProjectModelsCard({
  value,
  onChange,
  capabilities,
  i2vError,
  options,
  candidates,
  candidatesError,
  providers,
  customProviders = EMPTY_CUSTOM_PROVIDERS,
  globalDefaults,
  videoGenerateAudio,
  globalVideoGenerateAudio = true,
  onVideoGenerateAudioChange,
  usesReferenceImages,
  showDuration = true,
}: ProjectModelsCardProps) {
  const { t } = useTranslation(["templates", "dashboard"]);

  const endpointToMediaType = useEndpointCatalogStore((s) => s.endpointToMediaType);
  const endpointConstraints = useEndpointCatalogStore((s) => s.endpointConstraints);

  const planRiskProviders = useMemo(
    () => new Set(providers.filter((provider) => provider.plan_risk_hint).map((provider) => provider.id)),
    [providers],
  );

  const bucketLabels = useGenerationTypeBucketLabels();

  const executingVideo = executingVideoModel(value, globalDefaults, usesReferenceImages);
  const executingI2V = executingVideoModel(value, globalDefaults, false);
  const executingImage = executingImageModel(value, globalDefaults, "t2i");
  const executingImageI2I = executingImageModel(value, globalDefaults, "i2i");

  const withVideoLayer = (base: ModelConfigValue, patch: Partial<ModelConfigValue>): ModelConfigValue => {
    const next = { ...base, ...patch };
    const nextExecuting = executingVideoModel(next, globalDefaults, usesReferenceImages);
    if (nextExecuting === executingVideoModel(base, globalDefaults, usesReferenceImages)) return next;
    const nextDurations = catalogDurations(providers, customProviders, nextExecuting);
    const keepDuration = next.defaultDuration !== null && !!nextDurations?.includes(next.defaultDuration);
    return {
      ...next,
      defaultDuration: keepDuration ? next.defaultDuration : null,
      videoResolution: base.videoResolutions ? (base.videoResolutions[nextExecuting] ?? null) : null,
    };
  };

  const withImageLayer = (base: ModelConfigValue, patch: Partial<ModelConfigValue>): ModelConfigValue => {
    const next = { ...base, ...patch };
    const nextExecuting = executingImageModel(next, globalDefaults, "t2i");
    return nextExecuting === executingImageModel(base, globalDefaults, "t2i")
      ? next
      : {
          ...next,
          imageResolution: base.imageResolutions ? (base.imageResolutions[nextExecuting] ?? null) : null,
          imageQuality: null,
        };
  };

  const applyVideoLayer = (patch: Partial<ModelConfigValue>) => onChange(withVideoLayer(value, patch));
  const applyImageLayer = (patch: Partial<ModelConfigValue>) => onChange(withImageLayer(value, patch));

  const clearedFields = (channel: ModelChannel): Partial<ModelConfigValue> =>
    Object.fromEntries(CHANNEL_MODEL_FIELDS[channel].map((field) => [field, ""]));
  const resetChannel = (channel: ModelChannel) => {
    if (channel === "video") {
      applyVideoLayer(clearedFields("video"));
      onVideoGenerateAudioChange?.(null);
    } else if (channel === "image") {
      applyImageLayer(clearedFields("image"));
    } else {
      onChange({ ...value, ...clearedFields("text") });
    }
  };
  const resetAllChannels = () => {
    onChange({
      ...withImageLayer(withVideoLayer(value, clearedFields("video")), clearedFields("image")),
      ...clearedFields("text"),
    });
    onVideoGenerateAudioChange?.(null);
  };

  const videoSubFields: LayeredSubField[] = degradeSubFieldsToSaved([
    {
      key: "i2v",
      ...bucketLabels.i2v,
      bucket: "i2v",
      value: value.videoProviderI2V,
      options: candidates?.video.buckets.i2v ?? [],
      filtered: candidates?.video.filtered.i2v,
      effective: effectiveModel(value.videoBackend, globalDefaults.videoI2V, globalDefaults.video),
      auto: globalDefaults.auto?.i2v,
      onChange: (next: string) => applyVideoLayer({ videoProviderI2V: next }),
    },
    {
      key: "r2v",
      ...bucketLabels.r2v,
      bucket: "r2v",
      value: value.videoProviderR2V,
      options: candidates?.video.buckets.r2v ?? [],
      filtered: candidates?.video.filtered.r2v,
      effective: effectiveModel(value.videoBackend, globalDefaults.videoR2V, globalDefaults.video),
      auto: globalDefaults.auto?.r2v,
      onChange: (next: string) => applyVideoLayer({ videoProviderR2V: next }),
    },
  ], !!candidates);

  const imageSubFields: LayeredSubField[] = degradeSubFieldsToSaved([
    {
      key: "t2i",
      ...bucketLabels.t2i,
      bucket: "t2i",
      value: value.imageBackendT2I,
      options: candidates?.image.buckets.t2i ?? [],
      filtered: candidates?.image.filtered.t2i,
      effective: effectiveModel(value.imageBackendDefault, globalDefaults.imageT2I, globalDefaults.image),
      auto: globalDefaults.auto?.t2i,
      onChange: (next: string) => applyImageLayer({ imageBackendT2I: next }),
    },
    {
      key: "i2i",
      ...bucketLabels.i2i,
      bucket: "i2i",
      value: value.imageBackendI2I,
      options: candidates?.image.buckets.i2i ?? [],
      filtered: candidates?.image.filtered.i2i,
      effective: effectiveModel(value.imageBackendDefault, globalDefaults.imageI2I, globalDefaults.image),
      auto: globalDefaults.auto?.i2i,
      onChange: (next: string) => applyImageLayer({ imageBackendI2I: next }),
    },
  ], !!candidates);

  const videoModelError = (bucketReference: string, error: string | null) => {
    const reference = bucketReference || value.videoBackend;
    const status = reference ? candidates?.lifecycle?.[reference]?.status : undefined;
    return status === "discontinued" || status === "unavailable" ? null : error;
  };
  const executingVideoError = videoModelError(
    usesReferenceImages ? value.videoProviderR2V : value.videoProviderI2V,
    capabilities.videoModelError,
  );
  const executingI2VError = videoModelError(value.videoProviderI2V, i2vError);
  const { rawDurations, supportedDurations, voiceConsistency } = capabilities;
  const durationStale = capabilities.loading;

  const audioControl = lookupVideoAudioControl(providers, executingVideo, usesReferenceImages ? "r2v" : "i2v", customProviders);
  const audioLocked = audioControl === "always_on" || audioControl === "always_off";
  const audioConflict =
    audioControl === "always_on" && (videoGenerateAudio ?? globalVideoGenerateAudio) === false;

  const videoDurationNotDriven =
    lookupEndpointConstraints(executingVideo, customProviders, endpointConstraints)?.durationTierEmpty ?? false;

  const videoResolutionOptions = lookupResolutions(
    providers,
    executingVideo,
    customProviders,
    endpointToMediaType,
  ).options;

  const renderVideoOptionMeta = videoOptionMetaRenderer({
    t,
    providers,
    customProviders,
    endpointToMediaType,
    defaultRoute: usesReferenceImages ? "r2v" : "i2v",
  });

  const handleVideoChange = (next: string) => applyVideoLayer({ videoBackend: next });

  const handleImageChange = (next: string) => applyImageLayer({ imageBackendDefault: next });

  const handleDurationClick = (d: number | null) => {
    onChange({ ...value, defaultDuration: d });
  };

  const durationNoticeKey = useMemo(() => {
    if (durationStale) return null;
    const reason = durationOutOfRangeReason(value.defaultDuration, capabilities);
    if (reason === null) return null;
    return {
      model: "duration_unsupported_notice",
      reference: "duration_unsupported_reference_notice",
      end_frame: "duration_unsupported_end_frame_notice",
      resolution: "duration_unsupported_resolution_notice",
    }[reason];
  }, [value.defaultDuration, capabilities, durationStale]);

  const renderResolutionField = (
    backend: string,
    resolution: string | null,
    onResolutionChange: (v: string | null) => void,
    label = t("resolution_label"),
    flagStale = false,
  ) => {
    const res = lookupResolutions(providers, backend, customProviders, endpointToMediaType);
    const hasOptions = res.options.length > 0;
    const stale = flagStale && res.isKnown && !res.isCustom && resolutionStale(resolution, res.options);
    if (!hasOptions && !stale) return null;
    const constraints = lookupEndpointConstraints(backend, customProviders, endpointConstraints);
    const sizeFixed = constraints?.sizeFixed ?? false;
    return (
      <div className="flex flex-col gap-1">
        <div className="flex items-center gap-2">
          <span className="text-xs font-medium text-muted-foreground">{label}</span>
          {hasOptions && (
            <ResolutionPicker
              mode={res.isCustom ? "combobox" : "select"}
              options={res.options}
              value={resolution}
              onChange={onResolutionChange}
              placeholder={resolutionPlaceholder(constraints, t)}
              aria-label={label}
              disabled={sizeFixed}
            />
          )}
        </div>
        {sizeFixed && <p className="text-xs text-muted-foreground">{t("resolution_fixed_hint")}</p>}
        {stale && (
          <InlineWarning
            message={t("resolution_unavailable_notice", { value: resolution })}
            action={{ label: t("resolution_reset_default"), onClick: () => onResolutionChange(null) }}
          />
        )}
      </div>
    );
  };

  const renderImageQualityField = () => {
    const qualities = lookupQualities(providers, executingImage, customProviders);
    if (qualities.length === 0) return null;
    const quality = storedValue(value.imageQuality);
    const stale = quality !== null && !qualities.includes(quality);
    const setQuality = (next: string | null) => onChange({ ...value, imageQuality: next });
    return (
      <div className="flex flex-col gap-1">
        <div className="flex items-center gap-2">
          <span className="text-xs font-medium text-muted-foreground">{t("quality_label")}</span>
          <ResolutionPicker
            mode="select"
            options={qualities}
            value={quality}
            onChange={setQuality}
            placeholder={t("quality_auto_placeholder")}
            aria-label={t("quality_label")}
          />
        </div>
        {stale && (
          <InlineWarning
            message={t("quality_unavailable_notice", { value: quality })}
            action={{ label: t("quality_reset_auto"), onClick: () => setQuality(null) }}
          />
        )}
      </div>
    );
  };

  const audioOverride = onVideoGenerateAudioChange ? (videoGenerateAudio ?? null) : null;
  const overrideCount = countModelOverrides(value, audioOverride);

  const globalChannelModel: Record<ModelChannel, string | undefined> = {
    video: effectiveModel(usesReferenceImages ? globalDefaults.videoR2V : globalDefaults.videoI2V, globalDefaults.video),
    image: effectiveModel(globalDefaults.imageT2I, globalDefaults.image),
    text: effectiveModel(globalDefaults.textDefault),
  };
  const channelAuto: Record<ModelChannel, string | null | undefined> = {
    video: globalChannelModel.video ? undefined : globalDefaults.auto?.[usesReferenceImages ? "r2v" : "i2v"],
    image: globalChannelModel.image ? undefined : globalDefaults.auto?.t2i,
    text: globalChannelModel.text ? undefined : globalDefaults.auto?.text,
  };
  const channelSource = (channel: ModelChannel, title: string) => {
    if (!channelOverridden(channel, value, audioOverride)) return null;
    return (
      <div className="flex shrink-0 items-center gap-1.5">
        <Badge>{t("dashboard:model_project_source")}</Badge>
        <Button
          variant="ghost"
          size="xs"
          aria-label={t("dashboard:model_channel_reset_aria", { channel: title })}
          onClick={() => resetChannel(channel)}
        >
          {t("dashboard:model_channel_reset")}
        </Button>
      </div>
    );
  };

  const splitImageResolution = Boolean(
    value.imageResolutions &&
      executingImage &&
      executingImageI2I &&
      executingImage !== executingImageI2I,
  );
  const t2iResolution = value.imageResolutions
    ? (value.imageResolutions[executingImage] ?? null)
    : value.imageResolution;
  const i2iResolution = value.imageResolutions
    ? (value.imageResolutions[executingImageI2I] ?? null)
    : null;
  const setImageResolution = (model: string, next: string | null) =>
    onChange(
      value.imageResolutions
        ? {
            ...value,
            imageResolution: model === executingImage ? next : value.imageResolution,
            imageResolutions: { ...value.imageResolutions, [model]: next },
          }
        : { ...value, imageResolution: next },
    );

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-2 pr-2">
        <TabHeader title={t("dashboard:project_settings_tab_models")} />
        {overrideCount > 0 && (
          <Button variant="ghost" size="sm" onClick={resetAllChannels}>
            <RotateCcw data-icon="inline-start" />
            {t("dashboard:model_overrides_reset_all")}
          </Button>
        )}
      </div>

      <ChannelCard title={t("model_video")} source={channelSource("video", t("model_video"))}>
        <LayeredModelFields
          defaultLabel={t("model_video_default")}
          defaultValue={value.videoBackend}
          defaultOptions={options.videoBackends}
          onDefaultChange={handleVideoChange}
          emptyLabel={t("use_global_default")}
          emptyHint={
            globalDefaults.video
              ? t("current_global_default", { value: globalDefaults.video })
              : undefined
          }
          defaultEffective={globalDefaults.video || undefined}
          defaultAuto={channelAuto.video}
          providerNames={options.providerNames}
          modelNames={options.modelNames}
          renderOptionMeta={renderVideoOptionMeta}
          subFields={videoSubFields}
          subFieldsError={candidatesError}
          lifecycle={candidates?.lifecycle}
        >
        {executingVideo && (
          <VideoModelSpecBar
            durations={rawDurations}
            resolutions={videoResolutionOptions}
            tier={voiceConsistency}
          />
        )}

        {usesReferenceImages && value.videoResolutions && renderResolutionField(
          executingI2V,
          value.videoResolutions[executingI2V] ?? null,
          (v) => onChange({ ...value, videoResolutions: { ...value.videoResolutions, [executingI2V]: v } }),
          `${bucketLabels.i2v.label} · ${t("resolution_label")}`,
        )}
        {usesReferenceImages && executingI2VError && <InlineWarning message={executingI2VError} />}
        {renderResolutionField(
          executingVideo,
          value.videoResolution,
          (v) => onChange(value.videoResolutions
            ? { ...value, videoResolutions: { ...value.videoResolutions, [executingVideo]: v } }
            : { ...value, videoResolution: v }),
          usesReferenceImages && value.videoResolutions
            ? `${bucketLabels.r2v.label} · ${t("resolution_label")}`
            : t("resolution_label"),
        )}
        {executingVideoError && <InlineWarning message={executingVideoError} />}

        {showDuration && supportedDurations?.length === 0 && videoDurationNotDriven && (
          <div className="flex flex-col gap-2">
            <FieldTitle>{t("duration_label")}</FieldTitle>
            <p className="text-xs text-muted-foreground">{t("duration_not_driven_notice")}</p>
          </div>
        )}

        {showDuration && supportedDurations && supportedDurations.length > 0 && (
          <div className="flex flex-col gap-2">
            <FieldTitle>{t("duration_label")}</FieldTitle>
            <DurationControl
              options={supportedDurations}
              value={value.defaultDuration}
              onChange={handleDurationClick}
              disabled={durationStale}
            />
            {durationNoticeKey && (
              <InlineWarning
                message={t(durationNoticeKey, { value: value.defaultDuration })}
                action={{
                  label: t("duration_reset_auto"),
                  onClick: () => handleDurationClick(null),
                }}
              />
            )}
          </div>
        )}

        {onVideoGenerateAudioChange && (
          <div className="flex flex-col gap-2">
            <FieldTitle>{t("dashboard:generate_audio_label")}</FieldTitle>
            {audioLocked ? (
              <Badge variant="secondary">
                {t(audioControl === "always_on" ? "dashboard:project_audio_on" : "dashboard:project_audio_off")}
              </Badge>
            ) : (
              <SegmentedControl
                label={t("dashboard:audio_settings_sr_label")}
                className="max-w-full self-start overflow-x-auto"
                value={audioOverride === null ? "global" : audioOverride ? "on" : "off"}
                onChange={(next) => onVideoGenerateAudioChange(next === "global" ? null : next === "on")}
                options={[
                  { value: "global", label: t("dashboard:project_audio_global") },
                  { value: "on", label: t("dashboard:enabled_label") },
                  { value: "off", label: t("dashboard:disabled_label") },
                ]}
              />
            )}
            {audioConflict && (
              <InlineWarning
                message={t("dashboard:audio_switch_conflict_notice")}
                action={{
                  label: t("dashboard:audio_switch_conflict_action"),
                  onClick: () => onVideoGenerateAudioChange(true),
                }}
              />
            )}
          </div>
        )}
        </LayeredModelFields>
      </ChannelCard>

      <ChannelCard title={t("model_image")} source={channelSource("image", t("model_image"))}>
        <LayeredModelFields
          defaultLabel={t("model_image_default")}
          defaultValue={value.imageBackendDefault}
          defaultOptions={options.imageBackends}
          onDefaultChange={handleImageChange}
          emptyLabel={t("use_global_default")}
          emptyHint={
            globalDefaults.image
              ? t("current_global_default", { value: globalDefaults.image })
              : undefined
          }
          defaultEffective={globalDefaults.image || undefined}
          defaultAuto={channelAuto.image}
          providerNames={options.providerNames}
          modelNames={options.modelNames}
          subFields={imageSubFields}
          subFieldsError={candidatesError}
          lifecycle={candidates?.lifecycle}
        >
          {splitImageResolution ? (
            <>
              {renderResolutionField(
                executingImage,
                t2iResolution,
                (v) => setImageResolution(executingImage, v),
                `${bucketLabels.t2i.label} · ${t("resolution_label")}`,
                true,
              )}
              {renderResolutionField(
                executingImageI2I,
                i2iResolution,
                (v) => setImageResolution(executingImageI2I, v),
                `${bucketLabels.i2i.label} · ${t("resolution_label")}`,
                true,
              )}
            </>
          ) : executingImage ? (
            renderResolutionField(
              executingImage,
              t2iResolution,
              (v) => setImageResolution(executingImage, v),
              t("resolution_label"),
              true,
            )
          ) : (
            value.imageResolutions &&
            executingImageI2I &&
            renderResolutionField(
              executingImageI2I,
              i2iResolution,
              (v) => setImageResolution(executingImageI2I, v),
              `${bucketLabels.i2i.label} · ${t("resolution_label")}`,
              true,
            )
          )}
          {renderImageQualityField()}
        </LayeredModelFields>
      </ChannelCard>

      <ChannelCard title={t("model_text")} source={channelSource("text", t("model_text"))}>
        <TextTierFields
          value={{
            default: value.textBackendDefault,
            simple: value.textBackendSimple,
            complex: value.textBackendComplex,
            simpleReasoningEffort: value.textReasoningEffortSimple ?? "",
            complexReasoningEffort: value.textReasoningEffortComplex ?? "",
          }}
          onChange={(next) =>
            onChange({
              ...value,
              textBackendDefault: next.default,
              textBackendSimple: next.simple,
              textBackendComplex: next.complex,
              textReasoningEffortSimple: next.simpleReasoningEffort ?? "",
              textReasoningEffortComplex: next.complexReasoningEffort ?? "",
            })
          }
          options={options.textBackends}
          providerNames={options.providerNames}
          modelNames={options.modelNames}
          defaultLabel={t("use_global_default")}
          fallbacks={{
            default: effectiveModel(globalDefaults.textDefault),
            simple: effectiveModel(
              value.textBackendDefault,
              globalDefaults.textSimple,
              globalDefaults.textDefault,
            ),
            complex: effectiveModel(
              value.textBackendDefault,
              globalDefaults.textComplex,
              globalDefaults.textDefault,
            ),
          }}
          auto={globalDefaults.auto?.text}
          showTiers
          lifecycle={candidates?.lifecycle}
          reasoningMode="project"
          inheritedReasoning={{
            simple: globalDefaults.textReasoningSimple ?? "",
            complex: globalDefaults.textReasoningComplex ?? "",
          }}
          planRiskProviders={planRiskProviders}
        />
      </ChannelCard>
    </div>
  );
}

function storedValue(stored: string | null): string | null {
  const trimmed = stored?.trim();
  return trimmed ? trimmed : null;
}

function resolutionStale(stored: string | null, options: readonly string[]): boolean {
  const value = storedValue(stored)?.toLowerCase();
  return value !== undefined && !options.some((option) => option.trim().toLowerCase() === value);
}

function DurationControl({ options, value, onChange, disabled }: {
  options: readonly number[];
  value: number | null;
  onChange: (next: number | null) => void;
  disabled: boolean;
}) {
  const { t } = useTranslation(["templates", "dashboard"]);
  // 按模型支持的档位移动，避免在不连续的范围内提交无效秒数。
  const durations = [...options].sort((a, b) => a - b);
  const index = value === null ? -1 : durations.indexOf(value);
  const continuous = isContinuousIntegerRange(durations);
  const initial = durations.reduce((best, seconds) => Math.abs(seconds - 5) < Math.abs(best - 5) ? seconds : best);
  return (
    <div className="flex flex-wrap items-center gap-3">
      <SegmentedControl
        label={t("duration_label")}
        value={value === null ? "auto" : "custom"}
        onChange={(next) => onChange(next === "auto" ? null : index < 0 ? initial : value)}
        options={[
          { value: "auto", label: t("dashboard:auto_label"), disabled },
          { value: "custom", label: t("category.custom"), disabled },
        ]}
      />
      {value !== null && (
        <div className="flex min-w-32 max-w-[240px] flex-1 items-center gap-2">
          {durations.length > 1 && (
            <input
              type="range"
              aria-label={t("duration_label")}
              aria-valuetext={t("dashboard:duration_seconds_value_text", { value })}
              min={continuous ? durations[0] : 0}
              max={continuous ? durations.at(-1) : durations.length - 1}
              value={continuous ? value : Math.max(0, index)}
              disabled={disabled}
              onChange={(event) => onChange(continuous ? event.target.valueAsNumber : durations[event.target.valueAsNumber])}
              className="min-w-0 flex-1 accent-primary"
            />
          )}
          <span className="min-w-8 text-right text-sm font-medium tabular-nums">{value}s</span>
        </div>
      )}
    </div>
  );
}
