import { useId } from "react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";

import { DurationTierPicker } from "./DurationTierPicker";
import { EpisodeTargetDurationField } from "./EpisodeTargetDurationField";
import { Lock } from "lucide-react";
import { ROUTE_META } from "./model/generation-route-meta";
import { InlineWarning } from "@/components/shared/InlineWarning";
import { SpeechRateField } from "./SpeechRateField";
import { Input } from "@/components/ui/input";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { Textarea } from "@/components/ui/textarea";

import { type ProjectFacts, type ProjectSettingsForm, type StoryField } from "./model/project-settings-form";
import { SettingsBlock, TabHeader } from "./SettingsBlock";

const ASPECT_RATIOS = [
  { ratio: "9:16", labelKey: "portrait_9_16", glyph: "h-3.5 w-2" },
  { ratio: "16:9", labelKey: "landscape_16_9", glyph: "h-2 w-3.5" },
] as const;

interface ProjectBasicsCardProps {
  value: ProjectSettingsForm;
  savedValue: ProjectSettingsForm;
  onChange: (update: (prev: ProjectSettingsForm) => ProjectSettingsForm) => void;
  facts: ProjectFacts & { sourceLanguage: string | null };
}

export function ProjectBasicsCard({ value, savedValue, onChange, facts }: ProjectBasicsCardProps) {
  const { t } = useTranslation("dashboard");
  const aspectId = useId();
  const route = ROUTE_META[facts.generationRoute];

  return (
    <div className="flex flex-col gap-3">
      <TabHeader title={t("project_settings_tab_basics")} />

      <SettingsBlock title={t("project_settings_specs_title")}>
        <div className="grid grid-cols-1 gap-6 sm:grid-cols-2">
          <div className="flex flex-col gap-2">
            <h4 id={aspectId} className="text-xs font-medium text-muted-foreground">{t("aspect_ratio")}</h4>
            <div role="radiogroup" aria-labelledby={aspectId} className="flex flex-wrap gap-2">
              {ASPECT_RATIOS.map(({ ratio, labelKey, glyph }) => {
                const selected = value.aspectRatio === ratio;
                return (
                  <label
                    key={ratio}
                    className={cn(
                      "relative flex cursor-pointer items-center gap-2 rounded-lg border px-3 py-2 transition-colors has-focus-visible:ring-3 has-focus-visible:ring-ring/50",
                      selected ? "border-primary/60 bg-primary/10" : "border-border hover:bg-accent",
                    )}
                  >
                    <input
                      type="radio"
                      name={aspectId}
                      value={ratio}
                      checked={selected}
                      onChange={() => onChange((prev) => ({ ...prev, aspectRatio: ratio }))}
                      className="sr-only"
                    />
                    <span aria-hidden className={cn("rounded-xs border border-muted-foreground", glyph)} />
                    <span className="text-sm text-foreground">{t(labelKey)}</span>
                  </label>
                );
              })}
            </div>
            {value.aspectRatio !== savedValue.aspectRatio && <InlineWarning message={t("aspect_ratio_change_warning")} />}
          </div>
          <div className="flex flex-col gap-2">
            <h4 className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
              {t("generation_route")}
              <Tooltip>
                <TooltipTrigger aria-label={t("generation_route_locked")} className="cursor-help rounded-sm focus-visible:ring-2 focus-visible:ring-ring">
                  <Lock aria-hidden className="size-3.5" />
                </TooltipTrigger>
                <TooltipContent>{t("generation_route_locked")}</TooltipContent>
              </Tooltip>
            </h4>
            <div className="space-y-1">
              <div className="flex flex-wrap items-center gap-2 text-sm font-medium">
                {t(route.nameKey)}
                <span className="rounded bg-muted px-1.5 text-xs text-muted-foreground">{route.tag}</span>
              </div>
              <p className="text-xs text-muted-foreground">{t(route.descKey)}</p>
            </div>
          </div>
        </div>
      </SettingsBlock>

      {facts.contentMode === "ad" ? null : (
        <StoryBlock value={value} onChange={onChange} />
      )}

      <SettingsBlock title={t("project_settings_pacing_title")}>
        <div className="grid grid-cols-1 gap-5 sm:grid-cols-2">
          <SpeechRateField
            value={value.speechRate}
            onChange={(next) => onChange((prev) => ({ ...prev, speechRate: next }))}
            sourceLanguage={facts.sourceLanguage}
          />
          {facts.contentMode === "ad" ? (
            <DurationTierPicker
              value={value.adTargetDuration}
              onChange={(next) => onChange((prev) => ({ ...prev, adTargetDuration: next }))}
            />
          ) : (
            <EpisodeTargetDurationField
              value={value.episodeTargetDuration}
              onChange={(next) => onChange((prev) => ({ ...prev, episodeTargetDuration: next }))}
            />
          )}
        </div>
      </SettingsBlock>
    </div>
  );
}

const STORY_LINES: { field: StoryField; multiline: boolean }[] = [
  { field: "genre", multiline: false },
  { field: "theme", multiline: false },
  { field: "synopsis", multiline: true },
  { field: "world_setting", multiline: true },
];

function StoryBlock({ value, onChange }: Pick<ProjectBasicsCardProps, "value" | "onChange">) {
  const { t } = useTranslation("dashboard");
  const id = useId();
  return (
    <SettingsBlock title={t("project_settings_story_title")} description={t("project_settings_story_desc")}>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        {STORY_LINES.map(({ field, multiline }) => {
          const fieldId = `${id}-${field}`;
          const props = {
            id: fieldId,
            value: value.story[field],
            placeholder: t(`project_settings_story_placeholder_${field}`),
            onChange: (event: { target: { value: string } }) =>
              onChange((prev) => ({ ...prev, story: { ...prev.story, [field]: event.target.value } })),
          };
          return (
            <div key={field} className={cn("flex min-w-0 flex-col gap-1.5", multiline && "sm:col-span-2")}>
              <label htmlFor={fieldId} className="text-xs font-medium text-muted-foreground">
                {t(`project_settings_story_${field}`)}
              </label>
              {multiline ? <Textarea {...props} rows={2} className="min-h-14" /> : <Input {...props} />}
            </div>
          );
        })}
      </div>
    </SettingsBlock>
  );
}
