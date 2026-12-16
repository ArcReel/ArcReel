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

export function AssetHeroBanner({ project, episode, onEpisode, rows, loaded, quote }: {
  quote: EstimateState | null; loaded: boolean;
  project: string; episode: number | null;
  onEpisode: (episode: number | null) => void; rows: AssetSheetStatusRow[];
}) {
  const { t } = useTranslation(["assets", "dashboard", "common"]);
  const confirmLeave = useConfirmLeave();
  const [batch, setBatch] = useState<{ estimate: GenerationEstimate; episode: number | null; label: string }>();
  const data = useStudioProject();
  const { ready, total, label } = assetProgress(data);
  const [staleEstimate, setStaleEstimate] = useState<GenerationEstimate | null>(null);
  const loading = quote?.status === "loading";
  const estimate = quote?.status === "ready" ? quote.estimate : loading ? staleEstimate : null;
  if (quote?.status === "ready" && quote.estimate !== staleEstimate) setStaleEstimate(quote.estimate);
  const scope = (data?.episodes ?? []).map((ep, index) => ({
    episode: ep.episode,
    label: [t("common:episode_position_name", { position: index + 1 }), ep.title?.trim()].filter(Boolean).join(" · "),
  }));
  const current = scope.find(ep => ep.episode === episode);
  const all = episode === null;
  const relevant = all ? rows : rows.filter(row => row.appearances?.some(a => a.episode_id === episode));
  const missing = relevant.filter(row => row.status === "missing").length;
  const hasBatch = estimate && (estimate.targets.length > 0 || estimate.skipped.some(item => item.reason !== "reuse"));
  const complete = loaded && !loading && estimate && !hasBatch && !missing;
  const subtitle = missing ? t(all ? "project_missing" : "episode_missing", { n: missing })
    : complete ? t(all ? "sheets_ready" : relevant.length ? "sheet_batch_nothing" : "sheet_no_refs") : null;
  const price = estimate?.targets.length ? sheetPrice(estimate.targets) : null;
  return (
    <header className="flex min-h-[76px] flex-wrap items-center gap-x-4 gap-y-2 rounded-2xl border bg-card/60 px-4 py-2">
      <span role="img" aria-label={t("sheet_progress", { ready, total })}
        className="relative grid size-14 shrink-0 place-items-center text-xs font-semibold tabular-nums">
        <svg aria-hidden viewBox="0 0 40 40" className="absolute inset-0 -rotate-90 fill-none stroke-[3]">
          <circle cx="20" cy="20" r="18" className="stroke-muted" />
          <circle cx="20" cy="20" r="18" pathLength="1" strokeDasharray={`${total ? ready / total : 0} 1`}
            className="stroke-primary" />
        </svg>
        {label}
      </span>
      <div className="mr-auto flex min-w-0 max-w-56 flex-col gap-1">
        {scope.length ? (
          <AssetFilter label={t("dashboard:studio_episodes")} value={String(episode ?? "")}
            onChange={value => onEpisode(value ? Number(value) : null)}
            items={[{ value: "", label: t("all_episodes") }, ...scope.map(ep => ({ value: String(ep.episode), label: ep.label }))]} />
        ) : <span className="text-sm font-medium">{t("all_episodes")}</span>}
        <span className="min-h-4 text-xs text-muted-foreground">{subtitle}</span>
      </div>
      {complete && <span className="sg-status" data-pill data-state="succeeded">
        {t(all ? "project_ready" : "episode_ready")}
      </span>}
      {loading && !estimate && <AssetRowsSkeleton rows={1} />}
      {quote?.status === "failed" && <Button variant="outline" title={quote.message} onClick={quote.retry}>{t("retry")}</Button>}
      {hasBatch &&
        <Button className="h-9 max-w-full transition-[opacity,transform,scale,box-shadow]! disabled:opacity-70"
          disabled={loading} aria-busy={loading} variant={estimate.targets.length ? "default" : "outline"}
          onClick={() => confirmLeave(() => setBatch({ estimate, episode, label: current?.label ?? t("all_episodes") }))}>
          <Sparkles aria-hidden /><span className="truncate">{t(all ? "sheet_fill_all" : "sheet_fill")}</span>
          {price && <span className="truncate text-xs tabular-nums" title={price}>· {price}</span>}
        </Button>}
      {batch && <EpisodeSheets project={project} {...batch} onClose={() => setBatch(undefined)} />}
    </header>
  );
}
