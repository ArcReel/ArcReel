import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Sparkles } from "lucide-react";
import { useConfirmLeave } from "@/components/shared/edit-unit/LeaveGuard";
import { Button } from "@/components/ui/button";
import type { EstimateState } from "@/hooks/useGenerationEstimate";
import type { AssetSheetStatusRow, GenerationEstimate } from "@/types";
import { AssetRowsSkeleton } from "../shared/StudioSkeleton";
import { useStudioProject } from "../studio-context";
import { assetProgress } from "./model/gallery-model";
import { AssetFilter } from "./AssetFilter";
import { EpisodeSheets } from "./EpisodeSheets";
import { sheetPrice } from "./sheet-generation";

export function AssetHeroBanner({ project, episode, onEpisode, rows, quote }: {
  quote: EstimateState | null;
  project: string; episode: number | null;
  onEpisode: (episode: number | null) => void; rows: AssetSheetStatusRow[];
}) {
  const { t } = useTranslation(["assets", "dashboard", "common"]);
  const confirmLeave = useConfirmLeave();
  const [batch, setBatch] = useState<{ estimate: GenerationEstimate; episode: number; label: string }>();
  const data = useStudioProject();
  const { ready, total, label } = assetProgress(data);
  const estimate = quote?.status === "ready" ? quote.estimate : null;
  const scope = (data?.episodes ?? []).map((ep, index) => ({
    episode: ep.episode,
    label: [t("common:episode_position_name", { position: index + 1 }), ep.title?.trim()].filter(Boolean).join(" · "),
  }));
  const current = scope.find(ep => ep.episode === episode);
  const missing = rows.filter(row => row.status === "missing" && row.appearances?.some(a => a.episode_id === episode)).length;
  const price = estimate?.targets.length ? sheetPrice(estimate.targets) : null;
  return (
    <header className="flex flex-wrap items-center gap-x-5 gap-y-3 rounded-2xl border bg-card/60 px-4 py-3">
      <span role="img" aria-label={t("sheet_progress", { ready, total })}
        className="relative grid size-14 shrink-0 place-items-center text-xs font-semibold tabular-nums">
        <svg aria-hidden viewBox="0 0 40 40" className="absolute inset-0 -rotate-90 fill-none stroke-[3]">
          <circle cx="20" cy="20" r="18" className="stroke-muted" />
          <circle cx="20" cy="20" r="18" pathLength="1" strokeDasharray={`${total ? ready / total : 0} 1`}
            className="stroke-primary" />
        </svg>
        {label}
      </span>
      {scope.length > 0 && <div className="mr-auto flex min-w-0 max-w-56 flex-col gap-1">
        <AssetFilter label={t("dashboard:studio_episodes")} value={String(episode ?? "")}
          onChange={value => onEpisode(value ? Number(value) : null)}
          items={[{ value: "", label: t("all_episodes") }, ...scope.map(ep => ({ value: String(ep.episode), label: ep.label }))]} />
        {current && <span className="text-xs text-muted-foreground">{missing ? t("episode_missing", { n: missing }) :
          estimate && !estimate.targets.length ? t(estimate.skipped.length ? "sheet_batch_nothing" : "sheet_no_refs") : null}</span>}
      </div>}
      {quote?.status === "loading" && <AssetRowsSkeleton rows={1} />}
      {quote?.status === "failed" && <Button variant="outline" title={quote.message} onClick={quote.retry}>{t("retry")}</Button>}
      {estimate && current && (estimate.targets.length > 0 || estimate.skipped.length > 0) &&
        <Button className="h-9 max-w-full" variant={estimate.targets.length ? "default" : "outline"}
          onClick={() => confirmLeave(() => setBatch({ estimate, ...current }))}>
          <Sparkles aria-hidden />{t("sheet_fill")}
          {price && <span className="truncate text-xs tabular-nums" title={price}>· {price}</span>}
        </Button>}
      {batch && <EpisodeSheets project={project} {...batch} onClose={() => setBatch(undefined)} />}
    </header>
  );
}
