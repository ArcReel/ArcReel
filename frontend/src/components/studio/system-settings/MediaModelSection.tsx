import { readCustomProviders, readProviders } from "@/utils/providers/catalog-requests";
import { ProviderRowsSkeleton } from "../shared/StudioSkeleton";
import { Link } from "wouter";
import { settingsSectionPath } from "@/app-routes";

import { useState, useEffect, useCallback, useMemo } from "react";
import { useTranslation } from "react-i18next";
import { API } from "@/api";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import type {
  AutoBackendsResponse,
  DecisionTarget,
  RecommendationChange,
  SystemConfigSettings,
  SystemConfigOptions,
  SystemConfigPatch,
} from "@/types/system/system";
import type { CustomProviderInfo } from "@/types/providers/custom-provider";
import { AuxiliaryModelPicker } from "./AuxiliaryModelPicker";
import { ProviderModelSelect } from "@/components/shared/model-config/ProviderModelSelect";
import {
  LayeredModelFields,
  useGenerationTypeBucketLabels,
  type LayeredSubField,
} from "@/components/shared/model-config/LayeredModelFields";
import { degradeSubFieldsToSaved } from "@/components/shared/model-config/model-layers";
import { videoOptionMetaRenderer } from "@/components/shared/model-config/video-option-meta";
import { VideoModelSpecBar } from "@/components/shared/model-config/VideoModelSpecBar";
import { InlineWarning } from "@/components/shared/InlineWarning";
import { ModelLifecycleNotice } from "@/components/shared/model-config/ModelLifecycleNotice";
import { ConfigIssueNotice } from "./ConfigIssueNotice";
import { RecommendationNotice } from "./RecommendationNotice";
import { NarrationSpeedField } from "@/components/shared/model-config/NarrationSpeedField";
import {
  NarrationDirection,
  TtsAudition,
  TtsVoicesStatus,
  VoiceRefreshButton,
} from "@/components/shared/model-config/TtsAudition";
import { NarrationVoiceInput } from "@/components/shared/model-config/NarrationVoiceInput";
import { SaveBar } from "@/components/shared/edit-unit/SaveBar";
import { SettingsFooter } from "@/components/studio/system-settings/SettingsBody";
import { useEditUnit } from "@/components/shared/edit-unit/useEditUnit";
import { useAppStore } from "@/stores/app-store";
import { useConfigStatusStore, useSectionConfigIssues } from "@/stores/config-status-store";
import { useEndpointCatalogStore } from "@/stores/endpoint-catalog-store";
import { useDisplayNames } from "@/hooks/useDisplayNames";
import { useModelCandidates } from "@/hooks/useModelCandidates";
import { useTtsModelCapabilities } from "@/hooks/useTtsModelCapabilities";
import { errMsg, fallbackOnNonAbort } from "@/utils/async";
import {
  catalogDurations,
  lookupCatalogVideoAudio,
  lookupResolutions,
  lookupVideoAudioControl,
} from "@/utils/providers/provider-models";
import type { ProviderInfo, VideoRoute } from "@/types/providers/provider";

const MEDIA_MODEL_KEYS = [
  "text_generation_model",
  "default_video_backend",
  "default_video_backend_i2v",
  "default_video_backend_r2v",
  "default_image_backend",
  "default_image_backend_t2i",
  "default_image_backend_i2i",
  "default_audio_backend",
  "default_decision_backend",
  "narration_voice",
  "narration_speed",
  "narration_direction",
  "video_generate_audio",
  "video_poll_timeout_seconds",
] as const satisfies readonly (keyof SystemConfigPatch & keyof SystemConfigSettings)[];

type MediaModelFields = Pick<SystemConfigPatch, (typeof MEDIA_MODEL_KEYS)[number]>;

const RECOMMENDATION_DEFAULT_KEYS = {
  image: "default_image_backend",
  video: "default_video_backend",
  audio: "default_audio_backend",
} as const satisfies Record<RecommendationChange["media_type"], (typeof MEDIA_MODEL_KEYS)[number]>;

function fieldsFrom(settings: SystemConfigSettings | null): MediaModelFields {
  const fields: Record<string, unknown> = {};
  if (settings) for (const key of MEDIA_MODEL_KEYS) fields[key] = settings[key];
  return fields;
}

function changedFields(fields: MediaModelFields, saved: MediaModelFields): SystemConfigPatch {
  const patch: Record<string, unknown> = {};
  for (const key of MEDIA_MODEL_KEYS) {
    if (JSON.stringify(fields[key]) !== JSON.stringify(saved[key])) patch[key] = fields[key];
  }
  return patch;
}

function ChannelCard({
  title,
  description,
  children,
}: {
  title: string;
  description?: string;
  children: React.ReactNode;
}) {
  return (
    <section className="surface-raised flex flex-col gap-4 p-4 ring-1 ring-border/60">
      <div className="flex flex-col gap-1">
        <h3 className="text-sm font-medium">{title}</h3>
        {description && <p className="text-sm text-muted-foreground">{description}</p>}
      </div>
      {children}
    </section>
  );
}

function NoProviders({ cap }: { cap: string }) {
  const { t } = useTranslation("dashboard");
  return <p className="text-sm text-muted-foreground">
    {t(`no_${cap}_providers_hint`)}{" "}
    <Link className="text-primary hover:underline" href={settingsSectionPath("providers", { cap })}>{t("provider_enable")} →</Link>
    {cap === "image" && (
      <Link className="ml-3 inline-block text-primary hover:underline" href={settingsSectionPath("arcreel-agent")}>
        {t("agent_image_connect")} →
      </Link>
    )}
  </p>;
}

function FieldHint({ id, children }: { id?: string; children: React.ReactNode }) {
  return (
    <p id={id} className="text-xs text-muted-foreground">
      {children}
    </p>
  );
}

function DecisionModelCard({ decision, value, onChange, providerNames, modelNames }: {
  decision: NonNullable<SystemConfigOptions["decision"]>;
  value: string;
  onChange: (value: string) => void;
  providerNames: Record<string, string>;
  modelNames: Record<string, string>;
}) {
  const { t } = useTranslation("dashboard");
  const title = t("global_bucket_label_default_decision_backend");
  const keyOf = (item: DecisionTarget) => `${item.provider_id}/${item.model_id}`;
  const describe = (item: DecisionTarget) =>
    `${providerNames[item.provider_id] || item.provider_id} · ${modelNames[keyOf(item)] || item.model_id}`;
  const selected = value ? decision.candidates.find((item) => keyOf(item) === value) : decision.automatic;
  const choices = [
    { value: "", label: t("pm_decision_auto") },
    { value: "off", label: t("pm_decision_off") },
    ...decision.candidates.map((item) => ({ value: keyOf(item), label: describe(item) })),
  ];
  const modalities = [
    ["image_input", "tool_summary_media_type_image"],
    ["video_input", "media_type_video"],
    ["audio_input", "media_type_audio"],
  ] as const;
  return (
    <ChannelCard title={title} description={t("pm_decision_hint")}>
      <Select<string> value={value} items={choices} onValueChange={(next) => { if (next !== null) onChange(next); }}>
        <SelectTrigger aria-label={title} className="w-full">
          <SelectValue>{choices.find((item) => item.value === value)?.label ?? value}</SelectValue>
        </SelectTrigger>
        <SelectContent>
          {choices.map((item) => <SelectItem key={item.value} value={item.value}>{item.label}</SelectItem>)}
        </SelectContent>
      </Select>
      {selected ? (
        <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
          {!value && <span className="break-all">{describe(selected)}</span>}
          {modalities.map(([key, label]) => selected.capabilities[key] && (
            <span key={key} className="rounded-full bg-primary/10 px-2 py-0.5 font-medium text-primary">{t(label)}</span>
          ))}
          {!selected.capabilities.image_input && <span>{t("pm_decision_no_image")}</span>}
        </div>
      ) : value !== "off" && (
        <p className={value ? "text-sm text-warn" : "text-sm text-muted-foreground"}>
          {t(value ? "pm_decision_unavailable" : "pm_decision_empty")}
        </p>
      )}
    </ChannelCard>
  );
}

export function MediaModelSection() {
  const { t, i18n } = useTranslation("dashboard");

  const [loadError, setLoadError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const [settings, setSettings] = useState<SystemConfigSettings | null>(null);
  const [options, setOptions] = useState<SystemConfigOptions | null>(null);
  const {
    candidates,
    error: candidatesError,
    retrying: candidatesRetrying,
    reload: reloadCandidates,
  } = useModelCandidates();
  const [providers, setProviders] = useState<ProviderInfo[]>([]);
  const [customProviders, setCustomProviders] = useState<CustomProviderInfo[]>([]);
  const [auto, setAuto] = useState<AutoBackendsResponse | null>(null);
  const [recommendations, setRecommendations] = useState<RecommendationChange[]>([]);
  const issues = useSectionConfigIssues("default-models");
  const [pollTimeoutInput, setPollTimeoutInput] = useState<string | null>(null);

  const endpointToMediaType = useEndpointCatalogStore((s) => s.endpointToMediaType);
  const fetchEndpointCatalog = useEndpointCatalogStore((s) => s.fetch);
  useEffect(() => {
    if (customProviders.length > 0) void fetchEndpointCatalog();
  }, [customProviders.length, fetchEndpointCatalog]);

  const { providerNames: allProviderNames, modelNames: allModelNames } = useDisplayNames(
    providers,
    customProviders,
    options,
    candidates,
  );
  const bucketLabels = useGenerationTypeBucketLabels();

  const fetchConfig = useCallback(async (signal?: AbortSignal) => {
    const [res, catalog, custom, autoBackends, changes] = await Promise.all([
      API.getSystemConfig({ signal }),
      readProviders(i18n.language).catch(fallbackOnNonAbort("media-model-section:provider-models", [] as ProviderInfo[])),
      readCustomProviders(i18n.language).catch(fallbackOnNonAbort("media-model-section:custom-provider-models", [] as CustomProviderInfo[])),
      API.getAutoBackends().catch(fallbackOnNonAbort("media-model-section:auto-backends", null)),
      API.getRecommendationChanges().catch(
        fallbackOnNonAbort("media-model-section:recommendation-changes", { changes: [] as RecommendationChange[] }),
      ),
    ]);
    signal?.throwIfAborted();
    setLoadError(null);
    setSettings(res.settings);
    setOptions(res.options);
    setProviders(catalog);
    setCustomProviders(custom);
    setAuto(autoBackends);
    setRecommendations(changes.changes);
    return res.settings;
  }, [i18n.language]);

  useEffect(() => {
    const controller = new AbortController();
    // oxlint-disable-next-line react/set-state-in-effect -- 依赖变更时异步拉取配置后回写
    void fetchConfig(controller.signal).catch((error: unknown) => {
      if (!controller.signal.aborted) setLoadError(errMsg(error));
    });
    return () => controller.abort();
  }, [fetchConfig, reloadKey]);

  useEffect(() => {
    void reloadCandidates();
  }, [reloadCandidates]);

  const source = useMemo(() => fieldsFrom(settings), [settings]);
  const saveFields = useCallback(
    async (fields: MediaModelFields, saved: MediaModelFields) => {
      const patch = changedFields(fields, saved);
      const model = fields.default_audio_backend;
      if (model && model !== saved.default_audio_backend) {
        patch.narration_voice = fields.narration_voice;
        patch.narration_speed = fields.narration_speed;
        if (fields.narration_direction) patch.narration_direction = fields.narration_direction;
      }
      const res = await API.updateSystemConfig(patch);
      useAppStore.getState().invalidateCapabilities();
      await fetchConfig();
      void reloadCandidates();
      void useConfigStatusStore.getState().refresh();
      return fieldsFrom(res.settings);
    },
    [fetchConfig, reloadCandidates],
  );
  const unit = useEditUnit({ source, save: saveFields });
  const fields = unit.value;
  const setFields = unit.setValue;
  const onRecommendationResolved = useCallback(
    async (change: RecommendationChange, applied: boolean) => {
      if (applied && change.media_type !== "audio") {
        setFields((prev) => ({ ...prev, [RECOMMENDATION_DEFAULT_KEYS[change.media_type]]: change.recommended }));
      }
      useAppStore.getState().invalidateCapabilities();
      const latest = await fetchConfig();
      if (applied && change.media_type === "audio") {
        setFields((prev) => {
          if (
            prev.default_audio_backend !== fields.default_audio_backend ||
            prev.narration_voice !== fields.narration_voice ||
            prev.narration_direction !== fields.narration_direction ||
            prev.narration_speed !== fields.narration_speed
          ) return prev;
          return {
            ...prev,
            default_audio_backend: latest.default_audio_backend,
            narration_voice: latest.narration_voice,
            narration_speed: latest.narration_speed,
            narration_direction: latest.narration_direction,
          };
        });
      }
      void reloadCandidates();
      void useConfigStatusStore.getState().refresh();
    },
    [fetchConfig, fields, reloadCandidates, setFields],
  );
  const currentAudioBackend = fields.default_audio_backend || auto?.audio || "";
  const capabilities = useTtsModelCapabilities(currentAudioBackend, (model, caps) => {
    const first = caps.voices[0]?.id;
    if (!first) return;
    setFields((prev) =>
      prev.default_audio_backend === model && prev.narration_voice === undefined
        ? { ...prev, narration_voice: first }
        : prev,
    );
  });
  const loadingAudioVoices = Boolean(currentAudioBackend) && (capabilities === null || capabilities.refreshing);
  const audioVoices = capabilities?.voices ?? [];
  const changeAudioBackend = (backend: string) => {
    setFields((prev) => {
      if (backend === prev.default_audio_backend) return prev;
      if (backend && backend === unit.savedValue.default_audio_backend) {
        return {
          ...prev,
          default_audio_backend: backend,
          narration_voice: unit.savedValue.narration_voice,
          narration_speed: unit.savedValue.narration_speed,
          narration_direction: unit.savedValue.narration_direction,
        };
      }
      return {
        ...prev,
        default_audio_backend: backend,
        narration_voice: backend ? undefined : "",
        narration_speed: null,
        narration_direction: null,
      };
    });
  };

  if (!settings || !options) {
    if (loadError === null) return <ProviderRowsSkeleton rows={6} />;
    return (
      <div role="alert" className="flex flex-col items-start gap-2">
        <p className="text-sm text-destructive">{t("load_failed", { message: loadError })}</p>
        <Button
          variant="outline"
          size="sm"
          onClick={() => {
            setLoadError(null);
            setReloadKey((key) => key + 1);
          }}
        >
          {t("common:retry")}
        </Button>
      </div>
    );
  }

  const videoBackends: string[] = options.video_backends ?? [];
  const imageBackends: string[] = options.image_backends ?? [];
  const audioBackends: string[] = options.audio_backends ?? [];

  const currentVideo = fields.default_video_backend ?? "";
  const currentVideoI2V = fields.default_video_backend_i2v ?? "";
  const currentVideoR2V = fields.default_video_backend_r2v ?? "";
  const currentImage = fields.default_image_backend ?? "";
  const currentImageT2I = fields.default_image_backend_t2i ?? "";
  const currentImageI2I = fields.default_image_backend_i2i ?? "";
  const currentAudio = fields.video_generate_audio ?? false;
  const currentPollTimeout =
    fields.video_poll_timeout_seconds;

  const videoSubFields: LayeredSubField[] = degradeSubFieldsToSaved(
    [
        {
          key: "i2v",
          ...bucketLabels.i2v,
          bucket: "i2v",
          value: currentVideoI2V,
          options: candidates?.video.buckets.i2v ?? [],
          filtered: candidates?.video.filtered.i2v,
          effective: currentVideo || undefined,
          auto: auto?.i2v,
          onChange: (v) => setFields((prev) => ({ ...prev, default_video_backend_i2v: v })),
        },
        {
          key: "r2v",
          ...bucketLabels.r2v,
          bucket: "r2v",
          value: currentVideoR2V,
          options: candidates?.video.buckets.r2v ?? [],
          filtered: candidates?.video.filtered.r2v,
          effective: currentVideo || undefined,
          auto: auto?.r2v,
          onChange: (v) => setFields((prev) => ({ ...prev, default_video_backend_r2v: v })),
        },
    ],
    !!candidates,
  );

  const imageSubFields: LayeredSubField[] = degradeSubFieldsToSaved(
    [
        {
          key: "t2i",
          ...bucketLabels.t2i,
          bucket: "t2i",
          value: currentImageT2I,
          options: candidates?.image.buckets.t2i ?? [],
          filtered: candidates?.image.filtered.t2i,
          effective: currentImage || undefined,
          auto: auto?.t2i,
          onChange: (v) => setFields((prev) => ({ ...prev, default_image_backend_t2i: v })),
        },
        {
          key: "i2i",
          ...bucketLabels.i2i,
          bucket: "i2i",
          value: currentImageI2I,
          options: candidates?.image.buckets.i2i ?? [],
          filtered: candidates?.image.filtered.i2i,
          effective: currentImage || undefined,
          auto: auto?.i2i,
          onChange: (v) => setFields((prev) => ({ ...prev, default_image_backend_i2i: v })),
        },
    ],
    !!candidates,
  );

  const videoSpecBackend = currentVideo || auto?.i2v || "";
  const videoSpecTier = videoSpecBackend
    ? (lookupCatalogVideoAudio(providers, videoSpecBackend, customProviders)?.voiceConsistency ?? null)
    : null;
  const bucketAudioControl = (backend: string, route: VideoRoute) =>
    backend ? lookupVideoAudioControl(providers, backend, route, customProviders) : null;
  const i2vAudioControl = bucketAudioControl(currentVideoI2V || currentVideo || auto?.i2v || "", "i2v");
  const r2vAudioControl = bucketAudioControl(currentVideoR2V || currentVideo || auto?.r2v || "", "r2v");
  const audioLockedControl =
    i2vAudioControl === r2vAudioControl &&
    (i2vAudioControl === "always_on" || i2vAudioControl === "always_off")
      ? i2vAudioControl
      : null;
  const audioLocked = audioLockedControl !== null;
  const audioConflict =
    !currentAudio && (i2vAudioControl === "always_on" || r2vAudioControl === "always_on");
  const videoSpecDurations = videoSpecBackend
    ? catalogDurations(providers, customProviders, videoSpecBackend)
    : null;
  const videoSpecResolutions = videoSpecBackend
    ? lookupResolutions(providers, videoSpecBackend, customProviders, endpointToMediaType).options
    : [];

  const renderVideoOptionMeta = videoOptionMetaRenderer({ t, providers, customProviders, endpointToMediaType });
  const currentNarrationVoice = fields.narration_voice ?? audioVoices[0]?.id ?? "";
  const currentNarrationSpeed =
    fields.narration_speed;

  const lifecycle = candidates?.lifecycle;
  const recommendationNotice = (mediaType: RecommendationChange["media_type"]) => (
    <RecommendationNotice
      change={recommendations.find((change) => change.media_type === mediaType)}
      providerNames={allProviderNames}
      modelNames={allModelNames}
      onResolved={onRecommendationResolved}
    />
  );

  const auxiliaryChoices = options.auxiliary_text_models ?? [];
  const candidatesSubFieldsError = candidatesError
    ? { onRetry: () => void reloadCandidates(), retrying: candidatesRetrying }
    : undefined;

  return (
    <div className="flex flex-col gap-6">
      <header className="flex flex-col gap-1">
        <h2 className="text-xl font-semibold tracking-tight">{t("settings_default_models")}</h2>
        <p className="text-sm text-muted-foreground">{t("model_selection_desc")}</p>
      </header>
      <ConfigIssueNotice issues={issues} />

      <ChannelCard title={t("default_models_channel_video")}>
        {videoBackends.length > 0 ? (
          <LayeredModelFields
            defaultLabel={t("default_video_model")}
            defaultValue={currentVideo}
            defaultOptions={videoBackends}
            onDefaultChange={(v) => setFields((prev) => ({ ...prev, default_video_backend: v }))}
            emptyLabel={t("auto_select")}
            emptyHint={t("auto")}
            defaultAuto={auto?.i2v}
            providerNames={allProviderNames}
            modelNames={allModelNames}
            renderOptionMeta={renderVideoOptionMeta}
            subFields={videoSubFields}
            subFieldsError={candidatesSubFieldsError}
            lifecycle={lifecycle}
          >
            {videoSpecBackend && (
              <VideoModelSpecBar
                durations={videoSpecDurations}
                resolutions={videoSpecResolutions}
                tier={videoSpecTier}
              />
            )}
          </LayeredModelFields>
        ) : (
          <NoProviders cap="video" />
        )}
        {recommendationNotice("video")}

        <div className="flex flex-col gap-2">
          <Label className="items-start">
            <Checkbox
              checked={audioLocked ? audioLockedControl === "always_on" : currentAudio}
              disabled={audioLocked}
              onCheckedChange={(checked) => setFields((prev) => ({ ...prev, video_generate_audio: checked }))}
            />
            <span className="flex flex-col gap-1">
              {t("generate_audio")}
              <span className="text-xs text-muted-foreground">
                {audioLocked
                  ? t(
                      audioLockedControl === "always_on"
                        ? "audio_switch_locked_always_on"
                        : "audio_switch_locked_always_off",
                    )
                  : t("audio_support_hint")}
              </span>
            </span>
          </Label>
          {audioConflict && (
            <InlineWarning
              message={t("audio_switch_conflict_notice")}
              action={{
                label: t("audio_switch_conflict_action"),
                onClick: () => setFields((prev) => ({ ...prev, video_generate_audio: true })),
              }}
            />
          )}
        </div>

        <div className="flex flex-col gap-1.5">
          <Label htmlFor="video-poll-timeout-input">{t("video_poll_timeout_label")}</Label>
          <Input
            id="video-poll-timeout-input"
            type="text"
            inputMode="decimal"
            aria-describedby="video-poll-timeout-hint"
            value={pollTimeoutInput ?? String(currentPollTimeout)}
            onChange={(e) => {
              const raw = e.target.value;
              setPollTimeoutInput(raw);
              const next = Number(raw);
              if (raw.trim() !== "" && Number.isFinite(next)) {
                setFields((prev) => ({ ...prev, video_poll_timeout_seconds: next }));
              }
            }}
            onBlur={() => {
              if (pollTimeoutInput === null) return;
              const next = Number(pollTimeoutInput);
              const restored =
                pollTimeoutInput.trim() !== "" && Number.isFinite(next)
                  ? Math.round(next)
                  : unit.savedValue.video_poll_timeout_seconds;
              setFields((prev) => ({ ...prev, video_poll_timeout_seconds: restored }));
              setPollTimeoutInput(null);
            }}
            className="w-40"
          />
          <FieldHint id="video-poll-timeout-hint">{t("video_poll_timeout_hint")}</FieldHint>
        </div>
      </ChannelCard>

      <ChannelCard title={t("default_models_channel_image")}>
        {imageBackends.length > 0 ? (
          <LayeredModelFields
            defaultLabel={t("default_image_model")}
            defaultValue={currentImage}
            defaultOptions={imageBackends}
            onDefaultChange={(v) => setFields((prev) => ({ ...prev, default_image_backend: v }))}
            emptyLabel={t("auto_select")}
            emptyHint={t("auto")}
            defaultAuto={auto?.t2i}
            providerNames={allProviderNames}
            modelNames={allModelNames}
            subFields={imageSubFields}
            subFieldsError={candidatesSubFieldsError}
            lifecycle={lifecycle}
          />
        ) : (
          <NoProviders cap="image" />
        )}
        {recommendationNotice("image")}
      </ChannelCard>

      <ChannelCard title={t("default_models_channel_audio")} description={t("global_tts_inheritance_hint")}>
        {audioBackends.length > 0 ? (
          <div className="flex flex-col gap-3">
            <ProviderModelSelect
              value={currentAudioBackend}
              options={audioBackends}
              providerNames={allProviderNames}
              modelNames={allModelNames}
              onChange={changeAudioBackend}
              allowDefault
              defaultLabel={t("auto_select")}
              defaultHint={t("auto")}
              aria-label={t("default_audio_model")}
            />
            <ModelLifecycleNotice
              value={currentAudioBackend}
              notices={lifecycle}
              modelNames={allModelNames}
              onSwitch={changeAudioBackend}
            />
            {recommendationNotice("audio")}
          </div>
        ) : (
          <NoProviders cap="audio" />
        )}

        <div className="flex flex-col gap-1.5">
          <Label htmlFor="narration-voice-input" className="text-xs font-medium text-muted-foreground">
            {t("narration_voice_label")}
          </Label>
          <div className="flex items-center gap-1.5">
            <div className="min-w-28 flex-1">
              <NarrationVoiceInput
                id="narration-voice-input"
                aria-describedby="narration-voice-hint"
                disabled={!currentAudioBackend || capabilities?.supportedVoiceSources.includes("preset") === false}
                value={currentNarrationVoice}
                onChange={(narration_voice) =>
                  setFields((prev) => ({ ...prev, default_audio_backend: currentAudioBackend, narration_voice }))
                }
                voices={audioVoices}
                closedVoices={capabilities?.closedVoices}
                loading={loadingAudioVoices}
              />
            </div>
            <VoiceRefreshButton capabilities={capabilities} disabled={!currentAudioBackend} />
          </div>
          <FieldHint id="narration-voice-hint">
            {t(
              capabilities?.supportedVoiceSources.includes("preset") === false
                ? "tts_no_preset"
                : !settings.default_audio_backend && currentAudioBackend === auto?.audio && !currentNarrationVoice
                  ? "discovered_audio_model_hint"
                  : audioVoices.length > 0
                    ? capabilities?.closedVoices
                      ? "narration_voice_hint_closed"
                      : "project_narration_voice_hint_with_voices"
                    : "project_narration_voice_hint",
            )}
          </FieldHint>
          <TtsVoicesStatus capabilities={capabilities} />
        </div>
        <NarrationSpeedField
          id="narration-speed-input"
          value={currentNarrationSpeed ?? null}
          onChange={(narration_speed) => setFields((prev) => ({ ...prev, narration_speed }))}
          capabilities={capabilities}
          disabled={
            !fields.default_audio_backend ||
            (!currentNarrationVoice.trim() && !capabilities?.supportedVoiceSources.includes("prompt_only"))
          }
        />
        {capabilities?.supportsDirection && (
          <NarrationDirection
            value={fields.narration_direction}
            onChange={(narration_direction) =>
              setFields((prev) => ({
                ...prev,
                default_audio_backend: currentAudioBackend,
                narration_direction: narration_direction || null,
              }))
            }
          />
        )}
        {currentAudioBackend && (
          <TtsAudition
            backend={currentAudioBackend}
            voice={currentNarrationVoice}
            speed={currentNarrationSpeed}
            direction={fields.narration_direction}
            capabilities={capabilities}
          />
        )}
      </ChannelCard>

      {options.decision && (
        <DecisionModelCard
          decision={options.decision}
          value={fields.default_decision_backend ?? ""}
          providerNames={allProviderNames}
          modelNames={allModelNames}
          onChange={(value) => setFields((prev) => ({ ...prev, default_decision_backend: value }))}
        />
      )}

      <ChannelCard title={t("auxiliary_text_model")} description={t("auxiliary_text_hint")}>
        <AuxiliaryModelPicker choices={auxiliaryChoices} value={fields.text_generation_model ?? ""}
          providerNames={allProviderNames} modelNames={allModelNames}
          onChange={value => setFields(prev => ({ ...prev, text_generation_model: value }))} />
      </ChannelCard>

      {(unit.dirty || unit.status === "saving" || unit.status === "error") && (
        <SettingsFooter>
          <SaveBar unit={unit} />
        </SettingsFooter>
      )}
    </div>
  );
}
