import { useId, useRef } from "react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";

import type { NarrationDefaultsResponse } from "@/types";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { ModelLifecycleNotice, type ModelLifecycleNotices } from "@/components/shared/model-config/ModelLifecycleNotice";
import { NarrationSpeedField } from "@/components/shared/model-config/NarrationSpeedField";
import {
  NarrationDirection,
  TtsAudition,
  TtsVoicesStatus,
  VoiceRefreshButton,
} from "@/components/shared/model-config/TtsAudition";
import { NarrationVoiceInput } from "@/components/shared/model-config/NarrationVoiceInput";
import { ProviderModelSelect } from "@/components/shared/model-config/ProviderModelSelect";
import { useTtsModelCapabilities } from "@/hooks/useTtsModelCapabilities";
import { narrationDeliveryProblem, type NarrationDeliveryValue } from "./narration-delivery";

const FIELD_LABEL_CLS = "text-xs font-medium text-muted-foreground";

interface Props {
  defaults?: NarrationDefaultsResponse | null;
  value: NarrationDeliveryValue;
  onChange: (next: NarrationDeliveryValue) => void;
  audioBackends: string[];
  providerNames: Record<string, string>;
  modelNames: Record<string, string>;
  lifecycle?: ModelLifecycleNotices;
  hideSourceToggle?: boolean;
}

export function switchNarrationOverride(
  value: NarrationDeliveryValue,
  defaults: NarrationDefaultsResponse | null | undefined,
  override: boolean,
): NarrationDeliveryValue {
  return {
    ...value,
    override,
    audioBackend: override ? defaults?.audio_backend ?? "" : "",
    narrationVoice: override ? defaults?.narration_voice ?? "" : "",
    narrationDirection: override ? defaults?.narration_direction ?? "" : "",
    narrationSpeed: override ? defaults?.narration_speed ?? null : null,
  };
}

function describeModel(
  backend: string | null | undefined,
  providerNames: Record<string, string>,
  modelNames: Record<string, string>,
): string {
  if (!backend) return "—";
  const slash = backend.indexOf("/");
  if (slash === -1) return providerNames[backend] || backend;
  const provider = backend.slice(0, slash);
  const model = backend.slice(slash + 1);
  return `${providerNames[provider] || provider} · ${modelNames[backend] || model}`;
}

function DeliverySelector({
  delivery,
  onChange,
}: {
  delivery: NarrationDeliveryValue["delivery"];
  onChange: (delivery: NarrationDeliveryValue["delivery"]) => void;
}) {
  const { t } = useTranslation("dashboard");
  return (
    <div className="flex flex-col gap-2">
      <SegmentedControl<NarrationDeliveryValue["delivery"]>
        label={t("project_narration_delivery_title")}
        className="max-w-full self-start overflow-x-auto"
        value={delivery}
        options={[
          { value: "use_tts", label: t("project_narration_delivery_use_tts") },
          { value: "post_production", label: t("project_narration_delivery_post_production") },
        ]}
        onChange={onChange}
      />
      <p className="max-w-[42em] text-xs leading-relaxed text-muted-foreground">
        {delivery === "use_tts"
          ? t("project_narration_delivery_use_tts_desc")
          : t("project_narration_delivery_post_production_desc")}{" "}
        {t("project_narration_delivery_switch_hint")}
      </p>
    </div>
  );
}

function InheritedSummary({
  value,
  defaults,
  providerNames,
  modelNames,
  voiceLabel,
}: Pick<Props, "value" | "defaults" | "providerNames" | "modelNames"> & { voiceLabel: string }) {
  const { t } = useTranslation("dashboard");
  const backend = value.override ? value.audioBackend : defaults?.audio_backend;
  const speed = value.override ? value.narrationSpeed : defaults?.narration_speed;
  const direction = value.override ? value.narrationDirection : defaults?.narration_direction;
  return (
    <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1.5 rounded-lg border border-border/60 bg-muted/25 px-3.5 py-2.5 text-xs">
      <dt className="text-muted-foreground">{t("project_tts_model_label")}</dt>
      <dd className="break-words text-foreground">{describeModel(backend, providerNames, modelNames)}</dd>
      <dt className="text-muted-foreground">{t("narration_voice_label")}</dt>
      <dd className="break-words text-foreground">{voiceLabel || "—"}</dd>
      {speed != null && (
        <>
          <dt className="text-muted-foreground">{t("narration_speed_label")}</dt>
          <dd className="tabular-nums text-foreground">{speed}x</dd>
        </>
      )}
      {direction && (
        <>
          <dt className="text-muted-foreground">{t("tts_direction")}</dt>
          <dd className="break-words text-foreground">{direction}</dd>
        </>
      )}
    </dl>
  );
}

export function NarrationDeliveryFields({
  defaults,
  value,
  onChange,
  audioBackends,
  providerNames,
  modelNames,
  lifecycle,
  hideSourceToggle = false,
}: Props) {
  const { t } = useTranslation("dashboard");
  const idBase = useId();
  const voiceId = `${idBase}-voice`;
  const speedId = `${idBase}-speed`;
  const pendingModel = useRef<string | null>(null);
  const backend = value.override ? value.audioBackend : defaults?.audio_backend ?? "";
  const capabilities = useTtsModelCapabilities(value.delivery === "use_tts" ? backend : "", (resolved, profile) => {
    if (!value.override || pendingModel.current !== resolved || value.audioBackend !== resolved) return;
    pendingModel.current = null;
    const first = profile.voices[0]?.id;
    if (first && !value.narrationVoice) onChange({ ...value, narrationVoice: first });
  });
  const voices = capabilities?.voices ?? [];
  const loadingVoices = Boolean(backend) && (capabilities === null || capabilities.refreshing);
  const changeModel = (audioBackend: string) => {
    if (audioBackend === value.audioBackend) return;
    pendingModel.current = audioBackend;
    onChange({ ...value, audioBackend, narrationVoice: "", narrationSpeed: null, narrationDirection: "" });
  };
  const problem = narrationDeliveryProblem(value, capabilities?.supportedVoiceSources.includes("prompt_only"));
  const inheritedVoiceId = (value.override ? value.narrationVoice : defaults?.narration_voice) ?? "";
  const inheritedVoiceLabel = voices.find((v) => v.id === inheritedVoiceId)?.label || inheritedVoiceId;

  const voiceHint =
    capabilities?.supportedVoiceSources.includes("preset") === false
      ? t("tts_no_preset")
      : problem === "voice"
        ? t("project_narration_voice_required")
        : voices.length > 0
          ? t(capabilities?.closedVoices ? "narration_voice_hint_closed" : "project_narration_voice_hint_with_voices")
          : t("project_narration_voice_hint");

  return (
    <div className="flex flex-col gap-4">
      <DeliverySelector delivery={value.delivery} onChange={(delivery) => onChange({ ...value, delivery })} />

      {!hideSourceToggle && value.delivery === "use_tts" && (
        <SegmentedControl<"inherit" | "override">
          label={t("project_tts_source_label")}
          className="max-w-full self-start overflow-x-auto"
          value={value.override ? "override" : "inherit"}
          options={[
            { value: "inherit", label: t("project_tts_inherit") },
            { value: "override", label: t("project_tts_override") },
          ]}
          onChange={(next) => {
            pendingModel.current = null;
            onChange(switchNarrationOverride(value, defaults, next === "override"));
          }}
        />
      )}

      {(!value.override || value.delivery === "post_production") && (
        <InheritedSummary
          value={value}
          defaults={defaults}
          providerNames={providerNames}
          modelNames={modelNames}
          voiceLabel={inheritedVoiceLabel}
        />
      )}

      {!value.override && value.delivery === "use_tts" && defaults?.audio_backend && (
        <TtsAudition
          backend={defaults.audio_backend}
          voice={defaults.narration_voice}
          speed={defaults.narration_speed}
          direction={defaults.narration_direction}
          capabilities={capabilities}
          readOnly
        />
      )}

      {value.override && (value.delivery === "use_tts" || problem) && (
        <>
          <div className="flex flex-col gap-1.5">
            <div className={FIELD_LABEL_CLS}>{t("project_tts_model_label")}</div>
            <ProviderModelSelect
              value={value.audioBackend}
              options={audioBackends}
              providerNames={providerNames}
              modelNames={modelNames}
              onChange={changeModel}
              aria-label={t("project_tts_model_label")}
            />
            <ModelLifecycleNotice
              value={value.audioBackend}
              notices={lifecycle}
              modelNames={modelNames}
              onSwitch={changeModel}
            />
            {audioBackends.length === 0 ? (
              <p className="text-xs text-warn">{t("project_tts_no_models")}</p>
            ) : problem === "model" ? (
              <p className="text-xs text-warn">{t("project_tts_model_required")}</p>
            ) : null}
          </div>

          <div className="flex flex-col gap-1.5">
            <label htmlFor={voiceId} className={FIELD_LABEL_CLS}>
              {t("narration_voice_label")}
            </label>
            <div className="flex items-center gap-1.5">
              <div className="min-w-28 flex-1">
                <NarrationVoiceInput
                  id={voiceId}
                  disabled={capabilities?.supportedVoiceSources.includes("preset") === false}
                  value={value.narrationVoice}
                  onChange={(narrationVoice) => {
                    pendingModel.current = null;
                    onChange({ ...value, narrationVoice });
                  }}
                  voices={voices}
                  closedVoices={capabilities?.closedVoices}
                  loading={loadingVoices}
                  aria-describedby={`${voiceId}-hint`}
                  aria-invalid={problem === "voice"}
                />
              </div>
              <VoiceRefreshButton capabilities={capabilities} />
            </div>
            <p id={`${voiceId}-hint`} className={cn("text-xs", problem === "voice" ? "text-warn" : "text-muted-foreground")}>
              {voiceHint}
            </p>
            <TtsVoicesStatus capabilities={capabilities} />
          </div>

          <NarrationSpeedField
            id={speedId}
            value={value.narrationSpeed}
            onChange={(narrationSpeed) => onChange({ ...value, narrationSpeed })}
            capabilities={capabilities}
            disabled={problem !== null}
          />

          {capabilities?.supportsDirection && (
            <NarrationDirection
              value={value.narrationDirection}
              onChange={(narrationDirection) => onChange({ ...value, narrationDirection })}
            />
          )}

          <TtsAudition
            backend={value.audioBackend}
            voice={value.narrationVoice}
            speed={value.narrationSpeed}
            direction={value.narrationDirection}
            capabilities={capabilities}
          />
        </>
      )}
    </div>
  );
}
