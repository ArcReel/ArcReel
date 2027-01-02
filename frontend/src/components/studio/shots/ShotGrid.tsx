import { ShotMaterialMenu } from "./ShotMaterialMenu";
import { aspectValue, previewAspect } from "@/utils/preview-aspect";
import { useCanvasAgentMarkers } from "../agent/useCanvasAgentMarkers";
import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Check, Maximize2, X } from "lucide-react";
import { cn } from "cn";
import { useIsMobile } from "@/hooks/useIsMobile";
import { API } from "@/api";
import { CrossfadeImage } from "@/components/studio/shared/CrossfadeImage";
import { Button } from "@/components/ui/button";
import { useProjectsStore } from "@/stores/projects-store";
import { useStudio, useStudioProject } from "../studio-context";
import { useStudioScrollMemory, useStudioStore } from "../studio-store";
import { isFiltered, matchesShot, useShotsView, type EpisodeScriptRead } from "./episode-shots";
import { ShotFilterControls } from "./ShotFilter";
import { SortableHandle, SortableItem, SortableList } from "@/components/shared/sortable/SortableList";
import { InsertShot, ShotMarks, useShotOrder } from "./ShotFilmstripDock";
import { ShotPresence } from "./ShotPresence";
import { resolveRemainingSeconds } from "../shared/DraftBadge";
import { ShotBatchBar } from "./ShotBatchBar";

/**
 * 全集网格：只盖住舞台。点「选择」后才出现勾选；批量生成仅处理勾选的镜头。
 */
export function ShotGrid({ read, open = true, instant }: { read: EpisodeScriptRead; open?: boolean; instant?: boolean }) {
  return <ShotPresence className="shot-grid absolute inset-0 z-sticky" instant={instant}>
    {open && <GridContent read={read} />}
  </ShotPresence>;
}

function GridContent({ read }: { read: EpisodeScriptRead }) {
  const { t } = useTranslation("dashboard");
  const { location, go } = useStudio();
  const mobile = useIsMobile();
  const agentMarkers = useCanvasAgentMarkers();
  const [view, updateView] = useShotsView();
  const fingerprint = useProjectsStore((s) => s.getAssetFingerprint);
  const visible = read.shots.filter((shot) => matchesShot(shot, view));
  const [large, setLarge] = useState(false);
  const { sortDisabled, move } = useShotOrder(read);
  const aspect = previewAspect(useStudioProject());
  const portrait = aspectValue(aspect) < 1;
  const columns = mobile
    ? large ? "1fr" : "repeat(2,minmax(0,1fr))"
    : `repeat(auto-fill,minmax(min(100%,${(portrait ? 7 : 11) * (large ? 1.6 : 1)}rem),1fr))`;
  const duration = read.shots.reduce((sum, shot) => sum + (shot.row.duration_seconds ?? 0), 0);
  const selected = location.selection?.kind === "shot" ? location.selection.shot_id : null;
  const picked = useMemo(() => new Set(view.picked), [view.picked]);
  // 勾选存在视图状态里，返回原处、排序或删镜后按当前剧本过滤并保持剧本顺序再交给估算。
  const pickedIds = useMemo(() => {
    return read.shots.filter((shot) => picked.has(shot.id)).map((shot) => shot.id);
  }, [read.shots, picked]);
  const scrollKey = `shots.grid:${location.episode}`;
  const scroll = useStudioScrollMemory<HTMLDivElement>(scrollKey);
  const [restoring] = useState(() => !!useStudioStore.getState().pendingScroll[scrollKey]);
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    heading.current?.focus({ preventScroll: true });
    // 长集打开时把当前镜头滚进视野，不必从顶部找起。
    const shot = new URLSearchParams(window.location.search).get("shot");
    if (shot && !restoring) heading.current?.closest("section")?.querySelector(`ul [data-shot-id="${CSS.escape(shot)}"]`)?.scrollIntoView({ block: "nearest" });
    return () => {
      // 焦点随网格一起消失时（落回 body）才接管：落到胶片条上的当前镜头，没有则回到打开网格的位置。
      requestAnimationFrame(() => {
        if (document.activeElement && document.activeElement !== document.body) return;
        const shot = new URLSearchParams(window.location.search).get("shot");
        const tile = shot ? document.querySelector<HTMLElement>(`[data-testid="shot-strip-scroll"] [data-shot-id="${CSS.escape(shot)}"]`) : null;
        (tile ?? (opener?.isConnected ? opener : null))?.focus({ preventScroll: true });
      });
    };
  }, [restoring]);

  const toggle = (id: string) => {
    const next = new Set(picked);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    // 按本集顺序保存，估算与交接的清单顺序与画面一致。
    updateView({ picked: read.shots.map((shot) => shot.id).filter((key) => next.has(key)) });
  };

  return (
    <section data-testid="shot-grid" aria-labelledby="shot-grid-title"
      className="surface-island flex size-full flex-col">
      <div className="flex shrink-0 flex-wrap items-center gap-2 border-b border-border px-3 py-2">
        <h3 id="shot-grid-title" ref={heading} tabIndex={-1} className="mr-auto text-sm font-semibold outline-none">
          {t("shots_grid_open")} <span className="font-mono text-xs text-muted-foreground">{duration}s</span>
        </h3>
        <ShotFilterControls read={read} />
        <Button size="sm" variant="ghost" aria-pressed={large} onClick={() => setLarge(!large)}>
          <Maximize2 />{t(large ? "shots_grid_reset" : "shots_grid_enlarge")}
        </Button>
        <Button size="sm" variant={view.selecting ? "secondary" : "default"} onClick={() => updateView({ selecting: !view.selecting, picked: [] })}>
          {t(view.selecting ? "shots_select_done" : "shots_select")}
        </Button>
        <Button size="icon-sm" variant="ghost" aria-label={t("shots_grid_close")} title={t("shots_grid_close")}
          onClick={() => updateView({ grid: false, selecting: false, picked: [] })}>
          <X aria-hidden />
        </Button>
      </div>
      <div className="flex items-center justify-between px-3 pt-2 max-md:flex-wrap text-xs text-muted-foreground">
        {t(view.selecting ? "shots_grid_picking" : isFiltered(view) ? "shots_grid_filtered" : "shots_grid_browse")}
        {!view.selecting ? <InsertShot read={read} label /> : (() => {
          const allPicked = visible.length > 0 && visible.every((shot) => picked.has(shot.id));
          return (
            <Button size="sm" variant="ghost" disabled={!visible.length}
              onClick={() => updateView({ picked: allPicked ? [] : visible.map((shot) => shot.id) })}>
              {allPicked ? t("shots_select_clear") : t("shots_select_all_shown", { count: visible.length })}
            </Button>
          );
        })()}
      </div>
      <div ref={scroll} className="relative min-h-0 flex-1 overflow-y-auto p-3">
        {visible.length === 0 ? <p className="text-sm text-muted-foreground">{t("shots_no_results")}</p> : (
          <SortableList orientation="grid" disabled={sortDisabled} ids={visible.map((shot) => shot.id)} getName={(id) => id} onMove={(next) => void move(next)}>
            <ul className="grid gap-3" style={{ gridTemplateColumns: columns }}>
              {visible.map((shot) => {
                const thumb = shot.thumbnail
                  ? API.getFileUrl(location.project, shot.thumbnail, fingerprint(shot.thumbnail), { width: 320 })
                  : null;
                const draft = shot.video && shot.status?.current_video_role === "draft" ? shot.status : null;
                const status = draft?.current_video_draft_status;
                const remaining = status === "expiring_soon" ? resolveRemainingSeconds(draft?.current_video_draft_expires_at) : null;
                const expired = status === "expired" || status === "invalidated";
                const warning = status === "expiring_soon" || status === "incompatible";
                const activity = shot.task?.status === "failed" ? t("shots_failed")
                  : shot.status?.storyboard_status === "stale" ? t("shots_prompt_changed")
                  : shot.task?.status === "running" ? t("shots_generating")
                  : shot.task?.status === "queued" ? t("shots_queued") : null;
                const checked = picked.has(shot.id);
                return (
                  <SortableItem key={shot.id} id={shot.id} className="group min-w-0">
                    <button
                      type="button"
                      data-shot-id={shot.id}
                      {...(view.selecting ? { role: "checkbox", "aria-checked": checked } : { "aria-pressed": shot.id === selected })}
                      aria-label={shot.id}
                      onClick={() => view.selecting ? toggle(shot.id) : (go({ ...location, selection: { kind: "shot", shot_id: shot.id } }), updateView({ grid: false }))}
                      className={cn(
                        "sg-tile relative flex w-full flex-col overflow-hidden rounded-lg border border-border bg-card text-left outline-none focus-visible:ring-3 focus-visible:ring-ring/50",
                        shot.task?.status === "failed" ? "ring-1 ring-destructive" : shot.status?.storyboard_status === "stale" && "ring-1 ring-warn",
                        (view.selecting ? checked : shot.id === selected) && "border-primary ring-2 ring-primary",
                      )}
                    >
                      <span className="relative flex w-full items-center justify-center overflow-hidden bg-muted" style={{ aspectRatio: aspect.replace(":", "/") }}>
                        <CrossfadeImage
                          src={thumb}
                          alt=""
                          className="object-contain"
                          loading="lazy"
                          fallback={<span className="line-clamp-3 px-2 text-xs text-muted-foreground wrap-anywhere">{shot.excerpt}</span>}
                        />
                        <ShotMarks shot={shot} marker={agentMarkers.get(shot.id)} />
                        {view.selecting && <span className={cn("absolute top-1.5 left-1.5 grid size-5 place-items-center rounded-md border border-white/55 bg-black/45 text-white shadow-xs", checked && "border-primary bg-primary")}>
                          {checked && <Check className="size-3.5 stroke-[2.5]" />}</span>}
                      </span>
                      <span className="flex w-full items-center gap-1 px-2 py-1 text-xs">
                        <span className="font-mono font-semibold max-md:truncate">{shot.id}</span>
                        <span className={cn(
                          "ml-auto inline-flex items-center gap-1 truncate text-muted-foreground",
                          draft && !activity && (expired ? "text-destructive" : warning ? "text-warn" : "text-foreground/80"),
                        )}>
                          {draft && !activity && <span aria-hidden className={cn("size-1.5 shrink-0 rounded-full",
                            expired || warning ? "bg-current" : "bg-amber-500")} />}
                          <span className="truncate">
                            {activity ?? (!draft ? t(shot.video ? "shots_badge_video" : shot.image ? "shots_badge_image" : "shots_pending")
                              : status === "invalidated" ? t("video_draft_badge_invalidated")
                              : status === "incompatible" ? t("video_draft_badge_incompatible")
                              : expired ? t("shots_badge_video_draft_expired")
                              : remaining ? t("shots_badge_video_hours", { hours: Math.ceil(remaining / 3600) })
                              : t("shots_badge_video_draft"))}
                          </span>
                        </span>
                      </span>
                    </button>
                    {!view.selecting && <ShotMaterialMenu project={location.project} shot={shot}
                      className={cn(
                        "glass-media absolute top-1 rounded-full md:[@media(hover:hover)]:opacity-0 group-hover:opacity-100 group-focus-within:opacity-100 aria-expanded:opacity-100",
                        shot.task?.status === "failed" || shot.status?.storyboard_status === "stale" || shot.task?.status === "queued" ? "right-5" : "right-1",
                      )} />}
                    {!sortDisabled && <span className="shot-grip glass-media absolute top-1 left-1 rounded-md [@media(hover:hover)_and_(pointer:fine)]:opacity-0 focus-within:opacity-100 group-hover:opacity-100">
                      <SortableHandle label={t("shots_reorder", { id: shot.id })} /></span>}
                  </SortableItem>
                );
              })}
            </ul>
          </SortableList>
        )}
      </div>
      <ShotPresence className="shot-batch mx-2.5 mb-2.5 flex max-h-[60%] shrink-0 flex-col">
        {view.selecting && <ShotBatchBar picked={pickedIds} read={read} />}
      </ShotPresence>
    </section>
  );
}
