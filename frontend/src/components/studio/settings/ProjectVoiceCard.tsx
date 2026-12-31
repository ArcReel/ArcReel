import { ArrowRight } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { SegmentedControl } from "@/components/ui/segmented-control";
import type { ModelLifecycleNotices } from "@/components/shared/model-config/ModelLifecycleNotice";
import {
  NarrationDeliveryFields,
  switchNarrationOverride,
} from "@/components/shared/model-config/NarrationDeliveryFields";
import type { NarrationDeliveryValue } from "@/components/shared/model-config/narration-delivery";
import type { CharacterVoiceBinding, NarrationDefaultsResponse } from "@/types";
import type { ModelCapabilities } from "@/hooks/useModelCapabilities";
import type { GenerationRoute } from "@/utils/generation-mode";

import type { ProjectSettingsForm } from "./model/project-settings-form";
import { SettingsBlock, TabHeader } from "./SettingsBlock";

const VOICE_BINDINGS: readonly { value: CharacterVoiceBinding; labelKey: string; descKey: string }[] = [
  {
    value: "prompt",
    labelKey: "character_voice_binding_prompt_label",
    descKey: "character_voice_binding_prompt_desc",
  },
  {
    value: "reference_audio",
    labelKey: "character_voice_binding_reference_audio_label",
    descKey: "character_voice_binding_reference_audio_desc",
  },
];

interface ProjectVoiceCardProps {
  value: ProjectSettingsForm;
  onChange: (update: (prev: ProjectSettingsForm) => ProjectSettingsForm) => void;
  generationRoute: GenerationRoute;
  capabilities: Pick<ModelCapabilities, "supportsReferenceAudio" | "resolvedVideoBackend" | "loading" | "voiceConsistency">;
  narrationDefaults: NarrationDefaultsResponse | null;
  audioBackends: string[];
  providerNames: Record<string, string>;
  modelNames: Record<string, string>;
  lifecycle?: ModelLifecycleNotices;
  onOpenModelsTab?: () => void;
}

export function ProjectVoiceCard({
  value,
  onChange,
  generationRoute,
  capabilities,
  narrationDefaults,
  audioBackends,
  providerNames,
  modelNames,
  lifecycle,
  onOpenModelsTab,
}: ProjectVoiceCardProps) {
  const { t } = useTranslation("dashboard");
  const { resolvedVideoBackend, supportsReferenceAudio, loading, voiceConsistency } = capabilities;
  const model = resolvedVideoBackend ? (modelNames[resolvedVideoBackend] || resolvedVideoBackend) : "";
  const fallback = supportsReferenceAudio === false && value.voiceBinding === "reference_audio";
  const supportHint = loading
    ? t("character_voice_checking")
    : supportsReferenceAudio == null
      ? t("character_voice_unknown")
      : voiceConsistency === "none"
        ? model
          ? t("voice_consistency_none_desc_model", { model })
          : t("voice_consistency_none_desc")
        : supportsReferenceAudio
          ? model
            ? t("character_voice_supported_model", { model })
            : t("character_voice_supported")
          : generationRoute === "storyboard"
            ? model
              ? t("character_voice_no_frame_audio_model", { model })
              : t("character_voice_no_frame_audio")
            : model
              ? t("voice_consistency_fallback_model", { model })
              : t("voice_consistency_fallback");
  const binding = VOICE_BINDINGS.find(option => option.value === value.voiceBinding);

  const handleNarrationChange = (next: NarrationDeliveryValue) => {
    onChange((prev) => ({ ...prev, narration: next }));
  };

  return (
    <div className="flex flex-col gap-3">
      <TabHeader title={t("project_settings_tab_voice")} />

      <SettingsBlock
        title={t("project_narration_delivery_title")}
        aside={
          value.narration.delivery === "use_tts" ? (
            <SegmentedControl<"inherit" | "override">
              label={t("project_tts_source_label")}
              value={value.narration.override ? "override" : "inherit"}
              options={[
                { value: "inherit", label: t("project_tts_inherit") },
                { value: "override", label: t("project_tts_override") },
              ]}
              onChange={(next) =>
                handleNarrationChange(
                  switchNarrationOverride(value.narration, narrationDefaults, next === "override"),
                )
              }
            />
          ) : undefined
        }
      >
        <NarrationDeliveryFields
          defaults={narrationDefaults}
          value={value.narration}
          onChange={handleNarrationChange}
          audioBackends={audioBackends}
          providerNames={providerNames}
          modelNames={modelNames}
          lifecycle={lifecycle}
          hideSourceToggle
        />
      </SettingsBlock>

      <SettingsBlock title={t("character_voice_binding_title")}>
        <SegmentedControl<CharacterVoiceBinding>
          label={t("character_voice_binding_title")}
          className="max-w-full self-start overflow-x-auto"
          value={value.voiceBinding}
          options={VOICE_BINDINGS.map(option => ({
            value: option.value,
            label: t(option.labelKey),
            disabled: option.value === "reference_audio" && !supportsReferenceAudio,
          }))}
          onChange={(voiceBinding) => onChange(prev => ({ ...prev, voiceBinding }))}
        />
        <div className="max-w-[40em] space-y-1.5 text-xs leading-relaxed text-muted-foreground">
          <p role="status" className={fallback ? "text-warn" : undefined}>
            {supportHint}
          </p>
          {binding && supportsReferenceAudio && <p>{t(binding.descKey)}</p>}
          {!loading && !supportsReferenceAudio && onOpenModelsTab && (
            <Button
              type="button"
              variant="link"
              size="xs"
              className="h-auto px-0"
              onClick={onOpenModelsTab}
            >
              {t("character_voice_switch_model")}
              <ArrowRight aria-hidden data-icon="inline-end" />
            </Button>
          )}
        </div>
      </SettingsBlock>
    </div>
  );
}
