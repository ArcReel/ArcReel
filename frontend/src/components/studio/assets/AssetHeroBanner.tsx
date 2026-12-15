import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Sparkles } from "lucide-react";
import { useConfirmLeave } from "@/components/shared/edit-unit/LeaveGuard";
import { Button } from "@/components/ui/button";
import { useGenerationEstimate } from "@/hooks/useGenerationEstimate";
import type { AssetSheetStatusRow, EpisodeMeta, GenerationEstimate, GenerationEstimateRequest } from "@/types";
import { AssetRowsSkeleton } from "../shared/StudioSkeleton";
import { EpisodeSheets } from "./EpisodeSheets";
import { sheetPrice } from "./sheet-generation";

export function AssetHeroBanner({ project, episodes, episode, onEpisode, rows, pending }: {
  pending: boolean;
  project: string; episodes: EpisodeMeta[]; episode: number | null;
  onEpisode: (episode: number | null) => void; rows: AssetSheetStatusRow[];
}) {
  const { t } = useTranslation(["assets", "dashboard", "common"]);
  const confirmLeave = useConfirmLeave();
  const [batch, setBatch] = useState<{ estimate: GenerationEstimate; episode: number; label: string }>();
  const request = useMemo<GenerationEstimateRequest | null>(() => episode === null ? null :
    { action: "asset", scope: "batch", episode_id: episode }, [episode]);
  const quote = useGenerationEstimate(request);
  const estimate = quote?.status === "ready" ? quote.estimate : null;
  const ready = rows.filter(row => row.status === "current").length;
  const scope = episodes.map((ep, index) => ({
    episode: ep.episode,
    label: [t("common:episode_position_name", { position: index + 1 }), ep.title?.trim()].filter(Boolean).join(" · "),
  }));
  const current = scope.find(ep => ep.episode === episode);
  const missing = rows.filter(row => row.status === "missing" && row.appearances?.some(a => a.episode_id === episode)).length;
  const price = estimate?.targets.length ? sheetPrice(estimate.targets) : null;
  return (
    <header className="flex flex-wrap items-center gap-x-5 gap-y-3 rounded-2xl border bg-card/60 px-4 py-3">
      <div className="mr-auto flex min-h-14 items-center gap-3">
        {pending ? <AssetRowsSkeleton rows={1} /> : <>
          <span className="relative grid size-14 place-items-center text-xs font-semibold tabular-nums">
            <svg aria-hidden viewBox="0 0 40 40" className="absolute inset-0 -rotate-90 fill-none stroke-[3]">
              <circle cx="20" cy="20" r="18" className="stroke-muted" />
              <circle cx="20" cy="20" r="18" pathLength="1" strokeDasharray={`${rows.length ? ready / rows.length : 0} 1`}
                className="stroke-primary" />
            </svg>
            {ready}/{rows.length}
          </span>
          <div>
            <h2 className="font-semibold">{t("sheet_project")}</h2>
            <p className="text-xs text-muted-foreground">{t("sheet_progress", { ready, total: rows.length })}</p>
          </div>
        </>}
      </div>
      {scope.length > 0 && <div className="flex min-w-0 flex-col gap-1">
        <select aria-label={t("dashboard:studio_episodes")} className="focus-ring max-w-56 truncate rounded-lg bg-muted px-2 py-1 text-sm font-medium"
          value={episode ?? ""} onChange={e => onEpisode(e.target.value ? Number(e.target.value) : null)}>
          <option value="">{t("all_episodes")}</option>
          {scope.map(ep => <option key={ep.episode} value={ep.episode}>{ep.label}</option>)}
        </select>
        {current && <span className="text-xs text-muted-foreground">{missing ? t("episode_missing", { n: missing }) :
          estimate && !estimate.targets.length ? t(estimate.skipped.length ? "sheet_batch_nothing" : "sheet_no_refs") : null}</span>}
      </div>}
      {quote?.status === "loading" && <AssetRowsSkeleton rows={1} />}
      {quote?.status === "failed" && <Button variant="outline" title={quote.message} onClick={quote.retry}>{t("retry")}</Button>}
      {estimate && current && (estimate.targets.length > 0 || estimate.skipped.length > 0) &&
        <Button className="h-auto max-w-full flex-wrap whitespace-normal" variant={estimate.targets.length ? "default" : "outline"}
          onClick={() => confirmLeave(() => setBatch({ estimate, ...current }))}>
          <Sparkles aria-hidden />{t("sheet_fill")}
          {price && <span className="text-xs tabular-nums">{price}</span>}
        </Button>}
      {batch && <EpisodeSheets project={project} {...batch} onClose={() => setBatch(undefined)} />}
    </header>
  );
}
