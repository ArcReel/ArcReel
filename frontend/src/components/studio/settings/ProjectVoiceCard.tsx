import { useTranslation } from "react-i18next";

import { SegmentedControl } from "@/components/ui/segmented-control";
import type { ModelLifecycleNotices } from "@/components/shared/model-config/ModelLifecycleNotice";
import { NarrationDeliveryFields } from "@/components/shared/model-config/NarrationDeliveryFields";
import type { NarrationDeliveryValue } from "@/components/shared/model-config/narration-delivery";
import type { CharacterVoiceBinding, NarrationDefaultsResponse } from "@/types";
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
  narrationDefaults: NarrationDefaultsResponse | null;
  audioBackends: string[];
  providerNames: Record<string, string>;
  modelNames: Record<string, string>;
  lifecycle?: ModelLifecycleNotices;
}

export function ProjectVoiceCard({
  value,
  onChange,
  generationRoute,
  narrationDefaults,
  audioBackends,
  providerNames,
  modelNames,
  lifecycle,
}: ProjectVoiceCardProps) {
  const { t } = useTranslation("dashboard");
  const binding = VOICE_BINDINGS.find(option => option.value === value.voiceBinding);

  const handleNarrationChange = (next: NarrationDeliveryValue) => {
    onChange((prev) => ({ ...prev, narration: next }));
  };

  return (
    <div className="flex flex-col gap-3">
      <TabHeader title={t("project_settings_tab_voice")} />

      <SettingsBlock title={t("project_narration_delivery_title")}>
        <NarrationDeliveryFields
          defaults={narrationDefaults}
          value={value.narration}
          onChange={handleNarrationChange}
          audioBackends={audioBackends}
          providerNames={providerNames}
          modelNames={modelNames}
          lifecycle={lifecycle}
        />
      </SettingsBlock>

      {generationRoute === "reference_video" && (
        <SettingsBlock title={t("character_voice_binding_title")}>
          <SegmentedControl<CharacterVoiceBinding>
            label={t("character_voice_binding_title")}
            className="max-w-full self-start overflow-x-auto"
            value={value.voiceBinding}
            options={VOICE_BINDINGS.map(option => ({ value: option.value, label: t(option.labelKey) }))}
            onChange={(voiceBinding) => onChange(prev => ({ ...prev, voiceBinding }))}
          />
          {binding && <p className="max-w-[40em] text-xs text-muted-foreground">{t(binding.descKey)}</p>}
        </SettingsBlock>
      )}
    </div>
  );
}
