import { ShotVersionPopover, useRestore } from "./ShotVersionPopover";
import { ImageComparison } from "./ShotViewer";
import { useVersions } from "../shared/versions";
import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { LayoutGrid, Maximize2, Scissors } from "lucide-react";
import { API } from "@/api";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { Button } from "@/components/ui/button";
import {
  Dialog, DialogBody, DialogClose, DialogContent, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { isResourceBusy, useActiveResourceIds } from "@/stores/tasks-store";
import type { GridGeneration } from "@/types/generation/grid";
import { ApiRequestError } from "@/api/errors";
import { errMsg } from "@/utils/async";
import { useStudio } from "../studio-context";
import type { ShotFacts } from "./episode-shots";

const EpisodeGrids = createContext<GridGeneration[] | null>(null);

export function useEpisodeGrids() {
  return useContext(EpisodeGrids);
}

/** 舞台、检查器和批量栏共用本集待审列表。写后即使项目刷新失败也不再使用旧列表。 */
export function EpisodeGridsProvider({ enabled, children }: { enabled: boolean; children: ReactNode }) {
  const { location } = useStudio();
  const project = location.project;
  const revision = useProjectsStore((s) => s.projectSnapshotRevisions[project] ?? 0);
  const gridsRevision = useAppStore((s) => s.gridsRevision);
  const [grids, setGrids] = useState<{ key: string; list: GridGeneration[] } | null>(null);
  const key = `${project}::${location.episode}::${revision}::${gridsRevision}`;
  useEffect(() => {
    if (!enabled || location.episode === null) return;
    const controller = new AbortController();
    API.listGrids(project, { signal: controller.signal, reviewEpisode: location.episode })
      .then((list) => {
        if (!controller.signal.aborted) setGrids({ key, list });
      })
      .catch(() => { if (!controller.signal.aborted) setGrids({ key, list: [] }); });
    return () => controller.abort();
  }, [enabled, key, location.episode, project]);
  return <EpisodeGrids.Provider value={enabled && grids?.key === key ? grids.list : null}>{children}</EpisodeGrids.Provider>;
}

export function reviewableGrids(grids: GridGeneration[], shot: ShotFacts, fingerprint: (path: string) => number | null) {
  const current = shot.image ? fingerprint(shot.image) : null;
  return grids.filter((grid) => {
    if (grid.status !== "completed" || grid.split_at !== null || !grid.grid_image_path || !grid.scene_ids.includes(shot.id)) return false;
    if (!shot.image) return true;
    const composite = fingerprint(grid.grid_image_path);
    return current === null || composite === null || composite > current;
  });
}

export function useReviewableGrids(shot: ShotFacts) {
  const fingerprint = useProjectsStore(s => s.getAssetFingerprint);
  return reviewableGrids(useEpisodeGrids() ?? [], shot, fingerprint);
}

type GridAction = { type: "split"; digest: string } | { type: "discard"; digest?: string };

export function ShotGridSplit({ shot, shots, disabled, stage, children }: {
  shot: ShotFacts; shots: ShotFacts[]; disabled: boolean; stage?: boolean; children?: ReactNode;
}) {
  const { t } = useTranslation("dashboard");
  const { location: { project } } = useStudio();
  const pending = useEpisodeGrids();
  const grids = useReviewableGrids(shot);
  const revision = useAppStore(s => s.gridsRevision);
  const [open, setOpen] = useState<GridGeneration | null>(null);
  const [busy, setBusy] = useState(false);
  const active = useActiveResourceIds("grid", project);
  const latest = grids.at(-1);
  if (!latest && !open) return children ?? null;

  const commit = async (grid: GridGeneration, action: GridAction) => {
    if (busy || disabled || !pending) return;
    if (isResourceBusy("grid", project, grid.id)) {
      useAppStore.getState().pushToast(t("grid_regenerate_busy"), "info");
      return;
    }
    setBusy(true);
    try {
      let message: string;
      if (action.type === "discard") {
        await API.discardGrid(project, grid.id, { expectedSha256: action.digest });
        message = t("shots_grid_discarded");
      } else {
        const result = await API.splitGrid(project, grid.id, { expectedSha256: action.digest });
        message = t("shots_grid_split_done", { ids: result.updated_scene_ids.join(t("shots_id_separator")) });
      }
      setOpen(null);
      useAppStore.getState().invalidateGrids();
      const refreshed = await refreshAfterWrite(project, t, { scope: { episodes: [grid.episode] } });
      if (refreshed === "success") useAppStore.getState().pushToast(message, "success");
    } catch (error) {
      if (error instanceof ApiRequestError && (error.status === 409 || error.status === 404)) {
        setOpen(null);
        useAppStore.getState().invalidateGrids();
      }
      useAppStore.getState().pushToast(errMsg(error), "error");
    } finally {
      setBusy(false);
    }
  };

  const review = (grid: GridGeneration, inline: boolean) => (
    <GridReview key={`${grid.id}:${revision}:${inline}`} project={project} grid={grid} shots={shots}
      focus={inline ? shot.id : undefined} disabled={disabled || !pending || active.has(grid.id)} busy={busy}
      unavailable={!!pending && !pending.some(item => item.id === grid.id)}
      close={() => setOpen(null)} expand={() => setOpen(grid)}
      commit={action => void commit(grid, action)} />
  );

  return <>
    {stage && latest && review(latest, true)}
    {!stage && latest && (
      <div data-testid="shot-grid-pending" className="mb-3 space-y-1 rounded-xl bg-primary/5 p-2 text-sm">
        <p className="flex items-center gap-1.5 px-1 font-medium">
          <LayoutGrid aria-hidden className="size-4" />{t(shot.image ? "shots_grid_ready" : "shots_grid_pending")}
        </p>
        {grids.map(grid => (
          <div key={grid.id} className="flex flex-wrap items-center justify-between gap-1">
            {grids.length > 1 && <span className="text-xs text-muted-foreground">{new Date(grid.created_at).toLocaleString()}</span>}
            <Button size="sm" variant="outline" disabled={busy} onClick={() => setOpen(grid)}>{t("shots_grid_review")}</Button>
          </div>
        ))}
      </div>
    )}
    {open && review(open, false)}
  </>;
}

function GridReview({ project, grid, shots, focus, disabled, busy, unavailable, close, expand, commit }: {
  project: string; grid: GridGeneration; shots: ShotFacts[]; focus?: string;
  disabled: boolean; busy: boolean; unavailable: boolean;
  close: () => void; expand: () => void; commit: (action: GridAction) => void;
}) {
  const { t } = useTranslation(["dashboard", "common"]);
  const [preview, setPreview] = useState<{ src: string; digest: string } | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const members = grid.scene_ids.map(id => ({ id, shot: shots.find(item => item.id === id) }));
  const count = members.filter(member => member.shot).length;
  const blocked = busy || disabled || unavailable;
  useEffect(() => {
    const controller = new AbortController();
    let src: string | undefined;
    API.getGridPreview(project, grid.id, { signal: controller.signal })
      .then(({ blob, digest }) => {
        if (controller.signal.aborted) return;
        src = URL.createObjectURL(blob);
        setPreview({ src, digest });
      })
      .catch((reason) => {
        if (!controller.signal.aborted) setError(errMsg(reason));
      });
    return () => {
      controller.abort();
      if (src) URL.revokeObjectURL(src);
    };
  }, [project, grid.id]);

  const image = error ? <p role="alert">{error}</p> : preview ? (
    <div className="relative mx-auto w-fit max-w-full overflow-hidden rounded-lg">
      <img className={focus ? "block max-h-[100cqh] max-w-full" : "block max-h-[68dvh] max-w-full"}
        src={preview.src} alt={t("shots_grid_pending")} onLoad={() => setLoaded(true)} onError={() => setError(t("common:load_failed"))} />
      <div className="pointer-events-none absolute inset-0 grid" style={{
        gridTemplateColumns: `repeat(${grid.cols}, minmax(0, 1fr))`,
        gridTemplateRows: `repeat(${grid.rows}, minmax(0, 1fr))`,
      }}>
        {members.map(({ id }, index) => (
          <div key={id} className={focus === id ? "overflow-hidden p-1 text-left ring-2 ring-inset ring-white" : "overflow-hidden p-1 text-left"}>
            {(!focus || focus === id) && <span className="inline-block max-w-full truncate rounded bg-black/70 px-1.5 py-0.5 font-mono text-xs text-white">
              {focus ? `${index + 1} · ${id}` : index + 1}
            </span>}
          </div>
        ))}
      </div>
    </div>
  ) : <p role="status" className="text-muted-foreground">{t("common:loading")}</p>;

  const apply = (
    <Button size={focus ? "sm" : "default"} disabled={blocked || !count || !loaded || !!error}
      onClick={() => preview && commit({ type: "split", digest: preview.digest })}>
      <Scissors aria-hidden />{t("shots_grid_split", { count })}
    </Button>
  );
  const discard = (
    <Button size={focus ? "sm" : "default"} className={focus ? undefined : "mr-auto text-destructive"} variant="ghost"
      disabled={blocked || (!loaded && !error)} onClick={() => commit({ type: "discard", digest: error ? undefined : preview?.digest })}>
      {t(focus ? "shots_grid_discard" : "shots_grid_discard_full")}
    </Button>
  );

  if (focus) return (
    <div className="absolute inset-0 flex flex-col gap-2 overflow-y-auto bg-background p-2 text-foreground">
      <div className="flex min-h-20 flex-1 items-center justify-center [container-type:size]">{image}</div>
      <div className="flex flex-wrap items-center justify-center gap-1">
        {apply}
        <Button size="sm" variant="outline" onClick={expand}><Maximize2 aria-hidden />{t("shots_grid_expand")}</Button>
        {discard}
      </div>
    </div>
  );

  return (
    <Dialog open onOpenChange={next => { if (!next && !busy) close(); }}>
      <DialogContent size="xl" className="data-[size=xl]:max-w-6xl">
        <DialogHeader className="flex-row items-center justify-between">
          <DialogTitle>{t("shots_grid_review")}</DialogTitle>
          <GridVersions project={project} id={grid.id} disabled={blocked} />
        </DialogHeader>
        <DialogBody className="space-y-3">
          {image}
          {unavailable && <p role="alert" className="text-warn">{t("shots_grid_unavailable")}</p>}
          <ol className="divide-y divide-border text-sm">
            {members.map(({ id, shot }, index) => (
              <li key={id} className="flex flex-wrap items-baseline gap-x-2 py-2">
                <span className="font-mono font-medium">{index + 1} · {id}</span>
                {!shot ? <span className="text-warn">{t("shots_grid_member_gone")}</span> : <>
                  <span className="min-w-32 flex-1 wrap-anywhere text-muted-foreground">{shot.row.image_prompt || shot.excerpt}</span>
                  {shot.image && <span className="text-xs font-medium text-primary">{t("shots_grid_member_new_version")}</span>}
                </>}
              </li>
            ))}
          </ol>
        </DialogBody>
        <DialogFooter className="flex-wrap">
          {discard}
          <DialogClose render={<Button variant="outline" disabled={busy} />}>{t("common:cancel")}</DialogClose>
          {apply}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function GridVersions({ project, id, disabled }: { project: string; id: string; disabled: boolean }) {
  const history = useVersions(project, "grids", id);
  const [comparison, compare] = useState<string>();
  const list = history.list ?? [];
  const { blocked, restore } = useRestore("grids", id, disabled, list);
  if (!list.length && !history.retry) return null;
  return <>
    <ShotVersionPopover id={id} resource="grids" history={history} disabled={disabled} compare={group => compare(group ?? "")} />
    {comparison !== undefined && <ImageComparison project={project} resource="grids" id={id} list={list}
      initialGroup={comparison} blocked={blocked} restore={restore} onClose={() => compare(undefined)} />}
  </>;
}
