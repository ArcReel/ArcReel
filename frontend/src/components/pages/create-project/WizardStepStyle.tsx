import { useId } from "react";
import { useTranslation } from "react-i18next";
import { ChevronDown, Loader2 } from "lucide-react";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { DurationTierPicker } from "@/components/shared/model-config/DurationTierPicker";
import { EpisodeTargetDurationField } from "@/components/shared/model-config/EpisodeTargetDurationField";
import { SpeechRateField } from "@/components/shared/model-config/SpeechRateField";
import { ModelConfigSection, type ModelConfigValue } from "@/components/shared/model-config/ModelConfigSection";
import { NarrationDeliveryFields } from "@/components/shared/model-config/NarrationDeliveryFields";
import { narrationDeliveryProblem, type NarrationDeliveryValue } from "@/components/shared/model-config/narration-delivery";
import { StylePicker, type StylePickerValue } from "@/components/shared/model-config/StylePicker";
import type { AutoBackendsResponse, ProviderInfo, NarrationDefaultsResponse } from "@/types";
import type { CustomProviderInfo } from "@/types/providers/custom-provider";
import { modelsInherited } from "./inherited-models";
import { WizardSection } from "./WizardSection";

export interface WizardGenerationData {
  narrationDefaults: NarrationDefaultsResponse | null;
  options: {
    video: string[];
    image: string[];
    text: string[];
    audio: string[];
    providerNames: Record<string, string>;
    modelNames: Record<string, string>;
  };
  providers: ProviderInfo[];
  customProviders: CustomProviderInfo[];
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
}

export interface WizardDurationValue {
  targetDuration: number | null;
  episodeTargetDuration: number | null;
  speechRate: number | null;
}

export interface WizardStepStyleProps {
  stylePick: StylePickerValue;
  onStylePickChange: (next: StylePickerValue) => void;
  isAd: boolean;
  usesReferenceImages: boolean;
  duration: WizardDurationValue;
  onDurationChange: (next: WizardDurationValue) => void;
  models: ModelConfigValue;
  onModelsChange: (next: ModelConfigValue) => void;
  narration: NarrationDeliveryValue;
  onNarrationChange: (next: NarrationDeliveryValue) => void;
  data: WizardGenerationData | null;
  error: string | null;
  advancedOpen: boolean;
  onAdvancedOpenChange: (open: boolean) => void;
}

export function WizardStepStyle({
  stylePick,
  onStylePickChange,
  isAd,
  duration,
  onDurationChange,
  ...advanced
}: WizardStepStyleProps) {
  const { t } = useTranslation(["dashboard", "common"]);

  return (
    <div className="flex flex-col gap-6">
      <WizardSection title={t("wizard_style_title")}>
        <StylePicker value={stylePick} onChange={onStylePickChange} dense />
      </WizardSection>

      <WizardSection
        title={t("wizard_duration_title")}
        description={isAd ? t("wizard_duration_ad_desc") : t("wizard_duration_desc")}
      >
        <div className="flex flex-col gap-4">
          {isAd ? (
            <DurationTierPicker
              label={t("wizard_ad_total_duration")}
              value={duration.targetDuration}
              onChange={(targetDuration) => onDurationChange({ ...duration, targetDuration })}
            />
          ) : (
            <EpisodeTargetDurationField
              value={duration.episodeTargetDuration}
              onChange={(episodeTargetDuration) => onDurationChange({ ...duration, episodeTargetDuration })}
            />
          )}
          <SpeechRateField
            value={duration.speechRate}
            onChange={(speechRate) => onDurationChange({ ...duration, speechRate })}
          />
        </div>
      </WizardSection>

      <WizardAdvancedSettings isAd={isAd} {...advanced} />
    </div>
  );
}

type WizardAdvancedSettingsProps = Omit<
  WizardStepStyleProps,
  "stylePick" | "onStylePickChange" | "duration" | "onDurationChange"
>;

function advancedSummary(
  t: ReturnType<typeof useTranslation>["t"],
  { models, narration, data, error }: Pick<WizardAdvancedSettingsProps, "models" | "narration" | "data" | "error">,
): string {
  let modelsSummary: string;
  if (!data && !error) modelsSummary = t("wizard_advanced_models_loading");
  else if (!data || modelsInherited(models)) modelsSummary = t("wizard_advanced_models_inherit");
  else modelsSummary = t("wizard_advanced_models_custom");

  let narrationSummary: string;
  if (narration.delivery === "post_production") narrationSummary = t("project_narration_delivery_post_production");
  else if (narration.override) narrationSummary = t("wizard_advanced_narration_tts_override");
  else narrationSummary = t("wizard_advanced_narration_tts_inherit");

  return t("wizard_advanced_summary", { models: modelsSummary, narration: narrationSummary });
}

function WizardAdvancedSettings({
  isAd,
  usesReferenceImages,
  models,
  onModelsChange,
  narration,
  onNarrationChange,
  data,
  error,
  advancedOpen,
  onAdvancedOpenChange,
}: WizardAdvancedSettingsProps) {
  const { t } = useTranslation(["dashboard", "common"]);
  const hasProblem = narrationDeliveryProblem(narration) !== null;
  const summaryId = useId();

  return (
    <div className="rounded-lg border border-border">
      <Collapsible open={advancedOpen} onOpenChange={onAdvancedOpenChange}>
        <div className="flex items-center gap-3 px-3 py-2.5">
          <div id={summaryId} className="flex min-w-0 flex-1 flex-col gap-0.5">
            <h3 className="text-sm font-medium text-foreground">{t("wizard_advanced_title")}</h3>
            <p className="text-xs text-muted-foreground">
              {advancedSummary(t, { models, narration, data, error })}
            </p>
            {hasProblem && !advancedOpen && <p className="text-xs text-warn">{t("wizard_advanced_needs_fix")}</p>}
          </div>
          <CollapsibleTrigger render={<Button variant="outline" size="sm" aria-describedby={summaryId} />}>
            {advancedOpen ? t("wizard_advanced_collapse") : t("wizard_advanced_expand")}
            <ChevronDown aria-hidden data-icon="inline-end" className="group-aria-expanded/button:rotate-180" />
          </CollapsibleTrigger>
        </div>
        <CollapsibleContent keepMounted>
          <div className="flex flex-col gap-6 border-t border-border px-3 pt-4 pb-3">
            <WizardSection title={t("wizard_models_title")}>
              {!data && !error && (
                <p className="flex items-center gap-2 py-6 text-sm text-muted-foreground">
                  <Loader2 className="size-4 animate-spin" aria-hidden />
                  {t("wizard_models_loading")}
                </p>
              )}
              {error && (
                <Alert variant="destructive">
                  <AlertTitle>{t("wizard_models_load_failed")}</AlertTitle>
                  <AlertDescription>{error}</AlertDescription>
                </Alert>
              )}
              {data && (
                <ModelConfigSection
                  showSubFields={false}
                  value={models}
                  onChange={onModelsChange}
                  providers={data.providers}
                  customProviders={data.customProviders}
                  options={{
                    videoBackends: data.options.video,
                    imageBackends: data.options.image,
                    textBackends: data.options.text,
                    providerNames: data.options.providerNames,
                    modelNames: data.options.modelNames,
                  }}
                  globalDefaults={data.globalDefaults}
                  usesReferenceImages={usesReferenceImages}
                  enable={isAd ? { duration: false } : undefined}
                />
              )}
            </WizardSection>

            {data && (
              <WizardSection title={t("wizard_narration_title")}>
                <NarrationDeliveryFields
                  defaults={data.narrationDefaults}
                  value={narration}
                  onChange={onNarrationChange}
                  audioBackends={data.options.audio}
                  providerNames={data.options.providerNames}
                  modelNames={data.options.modelNames}
                />
              </WizardSection>
            )}
          </div>
        </CollapsibleContent>
      </Collapsible>
    </div>
  );
}
