import { cn } from "cn";
import { Check } from "lucide-react";
import { useTranslation } from "react-i18next";
import { SegmentedControl } from "@/components/ui/segmented-control";
import type { ArtifactCount, EpisodeMeta } from "@/types/project";
import { useStudio, useStudioProject } from "./studio-context";
import { STUDIO_STAGES, switchStage } from "./studio-location";
import { warmStudioStage } from "./studio-stage-chunks";

export function StudioStageNavigation() {
  const { t } = useTranslation("dashboard");
  const { location, layout, go } = useStudio();
  const episode = useStudioProject()?.episodes.find(entry => entry.episode === location.episode);
  const mobile = layout.mode === "mobile";
  return (
    <nav aria-label={t("studio_stages")} data-onboarding="studio-stages" className={mobile ? "min-w-0 flex-1" : "shrink-0"}>
      <SegmentedControl navigation label={t("studio_stages")} value={location.stage}
        className={mobile ? "flex w-full [&>button]:h-10 [&>button]:min-w-0 [&>button]:flex-1 [&>button]:gap-1 [&>button]:px-1 [&_.sg-seg-label]:truncate" : undefined}
        onChange={(stage) => go(switchStage(location, stage))}
        onPrefetch={warmStudioStage}
        options={STUDIO_STAGES.map((stage, index) => {
          const current = stage === location.stage;
          const done = stageComplete(stage, episode);
          return {
            value: stage,
            label: t(`studio_stage_${stage}`),
            badge: <span aria-hidden className={cn("grid size-[1.43rem] shrink-0 place-items-center rounded-full text-xs font-bold leading-none tabular-nums",
              mobile && "size-4 text-[.7rem]",
              current ? "bg-primary text-primary-foreground" : done ? "bg-(--sg-ok-soft) text-good" : "bg-card/60 text-muted-foreground")}>
              {done ? <Check className="size-3.5" /> : index + 1}
            </span>,
          };
        })} />
    </nav>
  );
}

function isCountDone(count?: ArtifactCount): boolean {
  return Boolean(count && count.total > 0 && count.available === count.total && !count.stale);
}

function stageComplete(stage: typeof STUDIO_STAGES[number], episode?: EpisodeMeta): boolean {
  if (!episode) return false;
  if (stage === "script") return episode.script_status === "generated" && !episode.needs_replan;
  if (stage === "shots") return isCountDone(episode.videos) && (!episode.storyboards?.total || isCountDone(episode.storyboards));
  return episode.status === "completed";
}
