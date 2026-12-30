import { useState, type Ref } from "react";
import { useTranslation } from "react-i18next";
import { ChevronDown, ChevronRight } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { previewAspect } from "@/utils/preview-aspect";
import { useStudio } from "../studio-context";
import { StudioSelect } from "../shared/StudioSelect";
import { useTargetSettings, type useVideoOutput } from "../shared/TargetOverrideControls";
import { mediaModelLabel } from "../shared/useMediaModelConfig";

type CountUnit = "shots_count_images" | "shots_count_videos" | "shots_batch_count_images" | "shots_batch_count_grid" | "shots_batch_count_videos";

export function ShotCountSelect({ unit, count, change, disabled }: {
  unit: CountUnit; count: number; change: (count: number) => void; disabled: boolean;
}) {
  const { t } = useTranslation("dashboard");
  return <StudioSelect label={t("shots_count_label")} value={String(count)} onChange={v => change(Number(v))}
    className="shrink-0 rounded-lg border-border/70 px-2 tabular-nums data-[size=default]:h-7"
    disabled={disabled} options={Array.from({ length: 8 }, (_, i) => ({
      value: String(i + 1), label: t(unit, { count: i + 1 }),
    }))} />;
}

export type MediaSpecProps = Parameters<typeof useTargetSettings>[0] & {
  disabled: boolean;
  audio?: boolean | null;
  resolvedResolution?: string | null;
  videoOutput?: ReturnType<typeof useVideoOutput>;
};

const displayRes = (res: string) => res.replace(/k$/, "K");

export function MediaSpecControl({ spec, unpriced, triggerRef }: { spec: MediaSpecProps; unpriced: boolean; triggerRef?: Ref<HTMLButtonElement> }) {
  const { t } = useTranslation("dashboard");
  const { go, location } = useStudio();
  const [open, setOpen] = useState(false);
  const { media, project, options, value, patch, disabled, audio, videoOutput: output } = spec;
  const { model, selected, resolutions, inherited, error, reload, field, size, picker } = useTargetSettings(spec);
  const video = media === "video";
  const draft = output?.mode === "draft";
  const overridden = Boolean(value[field] || (!draft && selected));
  const sizes = output?.finals ?? resolutions;
  const follow = output ? output.follow : inherited;
  const fixed = sizes.find(r => r.toLowerCase() === selected?.toLowerCase());
  const effective = output?.resolution ?? fixed ?? (sizes.length === 1 ? sizes[0] : follow ?? spec.resolvedResolution ?? selected);
  const resolution = effective && displayRes(effective);
  const name = mediaModelLabel(model, options ?? undefined) || t(video ? "shots_select_video_model" : "shots_select_image_model");
  const provider = model.split("/")[0];
  const title = [options?.provider_names?.[provider] || provider, name].filter(Boolean).join(" · ");
  const aspect = project && previewAspect(project);
  const suffix = video ? (audio == null ? null : t(audio ? "shots_spec_audio_on" : "shots_spec_audio_off")) : aspect;
  const summary = [resolution, suffix].filter(Boolean).join(" · ");
  const projectValue = video ? (audio == null ? null : t(audio ? "shots_spec_enabled" : "shots_spec_disabled"))
    : [aspect, project?.model_settings?.[model]?.quality].filter(Boolean).join(" · ");
  const row = "flex min-w-0 items-center justify-between gap-2";
  return <Popover open={open} onOpenChange={setOpen}>
    <PopoverTrigger ref={triggerRef} title={title} aria-label={[name, summary].filter(Boolean).join(" · ")} disabled={disabled}
      className="-ml-1.5 flex min-w-0 flex-1 items-center gap-1.5 rounded-lg px-1.5 py-1 text-left text-xs text-muted-foreground hover:bg-muted hover:text-foreground">
      {overridden && <span aria-hidden className="size-1.5 shrink-0 rounded-full bg-primary" />}
      <span className="min-w-0 truncate">{name}</span>
      <span className="inline-flex shrink-0 items-center gap-1 whitespace-nowrap">
        {summary && `· ${summary}`}
        <ChevronDown aria-hidden className="size-3 opacity-70" />
      </span>
    </PopoverTrigger>
    <PopoverContent align="start" className="glass-surface w-[300px] rounded-xl p-3 text-xs">
      {picker && <fieldset disabled={disabled} className={row}>
        <span className="shrink-0 text-muted-foreground">{t(video ? "shots_video_model" : "shots_image_model")}</span>
        <div className="flex min-w-0 flex-1 justify-end">{picker}</div>
      </fieldset>}
      {(resolution || sizes.length > 0) && <div className={row}>
        <span className="shrink-0 text-muted-foreground">{t("mat_resolution")}</span>
        {draft || sizes.length <= 1 ? (
          <span className="text-muted-foreground">{draft ? t("shots_spec_fixed_res", { resolution }) : resolution}</span>
        ) : (
          <StudioSelect label={t("mat_resolution")} disabled={disabled} value={fixed ?? ""}
            className="data-[size=default]:h-7"
            onChange={next => patch({ [size]: next || null })}
            options={[
              { value: "", label: [t("shots_spec_default"), follow && displayRes(follow)].filter(Boolean).join(" · ") },
              ...sizes.map(r => ({ value: r, label: displayRes(r) })),
            ]} />
        )}
      </div>}
      {!draft && selected && sizes.length > 0 && !fixed && (
        <span role="alert" className="text-destructive">{t("mat_incompatible")} · {selected}</span>
      )}
      {error && <div role="alert" className="flex items-center gap-1 text-destructive wrap-anywhere">
        {error}<Button variant="ghost" size="xs" onClick={reload}>{t("common:retry")}</Button>
      </div>}
      <div className={row}>
        <span className="text-muted-foreground">{t(video ? "shots_spec_native_audio" : "shots_spec_project_aspect")}</span>
        <Button variant="link" size="xs" className="h-auto shrink gap-0 px-0 text-right whitespace-normal"
          onClick={() => go({ ...location, view: "settings", settingsTab: "models" })}>
          {[projectValue, t("video_draft_settings")].filter(Boolean).join(" · ")}<ChevronRight aria-hidden />
        </Button>
      </div>
      {unpriced && <p className="text-muted-foreground">{t("shots_spec_unpriced_hint")}</p>}
      {overridden && <Button variant="link" size="xs" className="self-end px-0" disabled={disabled}
        onClick={() => { patch({ [field]: null, [size]: null }); setOpen(false); }}>
        {t("shots_spec_reset_default")}
      </Button>}
    </PopoverContent>
  </Popover>;
}
