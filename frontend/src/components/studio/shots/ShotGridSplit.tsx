import { ShotVersionPopover, useRestore } from "./ShotVersionPopover";
import { ImageComparison } from "./ShotViewer";
import { useVersions } from "../shared/versions";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { LayoutGrid, Scissors } from "lucide-react";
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

/** 检查器与批量栏同时响应联合图失效，写后项目刷新失败时也不再使用旧列表。 */
export function useEpisodeGrids(enabled = true) {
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
  return grids?.key === key ? grids.list : null;
}

export function reviewableGrids(grids: GridGeneration[], shot: ShotFacts, fingerprint: (path: string) => number | null) {
  const current = shot.image ? fingerprint(shot.image) : null;
  return grids.filter((grid) => {
    if (grid.status !== "completed" || grid.split_scene_ids.includes(shot.id) || !grid.grid_image_path || !grid.scene_ids.includes(shot.id)) return false;
    if (!shot.image) return true;
    const composite = fingerprint(grid.grid_image_path);
    return current === null || composite === null || composite > current;
  });
}

export function ShotGridSplit({ shot, shots, disabled }: { shot: ShotFacts; shots: ShotFacts[]; disabled: boolean }) {
  const { t } = useTranslation(["dashboard", "common"]);
  const { location } = useStudio();
  const fingerprint = useProjectsStore((s) => s.getAssetFingerprint);
  const pending = useEpisodeGrids();
  const grids = reviewableGrids(pending ?? [], shot, fingerprint);
  const [open, setOpen] = useState<GridGeneration | null>(null);
  const [busy, setBusy] = useState(false);
  const active = useActiveResourceIds("grid", location.project);
  if (!grids.length && !open) return null;
  const generating = (grid: GridGeneration) => {
    if (!isResourceBusy("grid", location.project, grid.id)) return false;
    useAppStore.getState().pushToast(t("grid_regenerate_busy"), "info");
    return true;
  };
  const split = async (grid: GridGeneration, digest: string, sceneIds: string[]) => {
    if (busy || generating(grid)) return;
    setBusy(true);
    try {
      const result = await API.splitGrid(location.project, grid.id, { expectedSha256: digest, sceneIds });
      setOpen(null);
      useAppStore.getState().invalidateGrids();
      // 写后刷新门控：刷新成功才报告完成，失败时由刷新提示接管。
      const refreshed = await refreshAfterWrite(location.project, t, { scope: { episodes: [grid.episode] } });
      if (refreshed === "success") {
        useAppStore.getState().pushToast(t("shots_grid_split_done", { ids: result.updated_scene_ids.join(t("shots_id_separator")) }), "success");
      }
    } catch (error) {
      // 审阅期间换图或已在别处切分，重新读取当前待审阅列表。
      if (error instanceof ApiRequestError && error.status === 409) {
        setOpen(null);
        useAppStore.getState().invalidateGrids();
      }
      useAppStore.getState().pushToast(errMsg(error), "error");
    } finally {
      setBusy(false);
    }
  };
  return (
    <div data-testid="shot-grid-pending" className="mb-3 space-y-2 rounded-xl bg-primary/5 p-3 text-sm">
      <p className="flex items-center gap-1.5 font-medium">
        <LayoutGrid aria-hidden className="size-4" />{t(shot.image ? "shots_grid_ready" : "shots_grid_pending")}
      </p>
      {shot.image && <p className="text-muted-foreground">{t("shots_grid_ready_keep")}</p>}
      <ul className="space-y-2">
        {grids.map((grid) => (
          <li key={grid.id} className="space-y-1">
            <p className="text-muted-foreground wrap-anywhere">
              {t("shots_grid_members", { ids: grid.scene_ids.join(t("shots_id_separator")) })}
              {grids.length > 1 ? ` ${t("shots_grid_created", { time: new Date(grid.created_at).toLocaleString() })}` : ""}
            </p>
            <GridVersions project={location.project} id={grid.id} disabled={disabled || busy} />
            <Button size="sm" variant="outline" disabled={disabled || busy || active.has(grid.id)} onClick={() => { if (!generating(grid)) setOpen(grid); }}>{t("shots_grid_review")}</Button>
          </li>
        ))}
      </ul>
      {open && (
        <GridReview project={location.project} grid={open} shots={shots} disabled={disabled || !pending || active.has(open.id)} busy={busy}
          unavailable={!!pending && !pending.some((grid) => grid.id === open.id)}
          close={() => setOpen(null)} split={(digest, ids) => void split(open, digest, ids)} />
      )}
    </div>
  );
}

/** 每次打开独立读取一次。关闭时取消未完成的读取并释放预览，晚到的响应不能更新下一次审阅。 */
function GridReview({ project, grid, shots, disabled, busy, unavailable, close, split }: {
  project: string; grid: GridGeneration; shots: ShotFacts[]; disabled: boolean; busy: boolean; unavailable: boolean;
  close: () => void; split: (digest: string, ids: string[]) => void;
}) {
  const { t } = useTranslation(["dashboard", "common"]);
  const [preview, setPreview] = useState<{ src: string; digest: string } | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const members = grid.scene_ids.map((id) => ({
    id, shot: shots.find((item) => item.id === id), done: grid.split_scene_ids.includes(id),
  }));
  const [selected, setSelected] = useState(() => members.filter(m => m.shot && !m.done).map(m => m.id));
  const ids = members.filter(m => m.shot && !m.done && selected.includes(m.id)).map(m => m.id);
  const count = ids.length;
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

  return (
    <Dialog open onOpenChange={(next) => { if (!next && !busy) close(); }}>
      <DialogContent size="lg">
        <DialogHeader><DialogTitle>{t("shots_grid_review")}</DialogTitle></DialogHeader>
        <DialogBody>
          <div className="space-y-3">
            {error ? (
              <p role="alert">{error}</p>
            ) : preview ? (
              <div className="relative mx-auto w-fit max-w-full overflow-hidden rounded-lg bg-muted">
                <img className="block max-h-[50dvh] max-w-full" src={preview.src}
                  alt={t("shots_grid_pending")} onLoad={() => setLoaded(true)} onError={() => setError(t("common:load_failed"))} />
                <div aria-hidden className="absolute inset-0 grid" style={{
                  gridTemplateColumns: `repeat(${grid.cols}, minmax(0, 1fr))`,
                  gridTemplateRows: `repeat(${grid.rows}, minmax(0, 1fr))`,
                }}>
                  {members.map(({ id, shot, done }, index) => (
                    <label key={id} htmlFor={`${grid.id}-cell-${index}`}
                      className={`border border-white/60 p-1.5 ${shot && !done ? "cursor-pointer hover:bg-white/10" : ""} ${ids.includes(id) ? "" : "bg-black/50"}`}>
                      <span className="rounded bg-black/70 px-1.5 py-0.5 font-mono text-xs text-white">{index + 1}</span>
                    </label>
                  ))}
                </div>
              </div>
            ) : (
              <p role="status" className="text-muted-foreground">{t("common:loading")}</p>
            )}
            {unavailable ? <p role="alert" className="text-warn">{t("shots_grid_unavailable")}</p>
              : <p>{t("shots_grid_split_scope", { count })}</p>}
            <ul className="flex flex-wrap gap-1.5">
              {members.map(({ id, shot, done }, index) => (
                <li key={id}>
                  <label className="flex cursor-pointer items-center gap-2 rounded-md border border-border px-2 py-1.5 text-xs has-disabled:cursor-default has-disabled:text-muted-foreground has-checked:border-primary/50 has-checked:bg-primary/5">
                    <input type="checkbox" id={`${grid.id}-cell-${index}`} aria-label={id}
                      className="size-4 accent-primary" checked={ids.includes(id)} disabled={!shot || done || disabled || busy || unavailable}
                      onChange={event => setSelected(event.target.checked ? [...selected, id] : selected.filter(sid => sid !== id))} />
                    <span className="text-muted-foreground">{index + 1}</span>
                    <span className="font-mono">{id}{!shot ? ` · ${t("shots_grid_member_gone")}` : !done && shot.image ? ` · ${t("shots_grid_member_new_version")}` : ""}</span>
                    {done && <span className="rounded bg-muted px-1.5 py-0.5">{t("shots_grid_member_split")}</span>}
                  </label>
                </li>
              ))}
            </ul>
          </div>
        </DialogBody>
        <DialogFooter>
          <DialogClose render={<Button variant="outline" disabled={busy} />}>{t("common:cancel")}</DialogClose>
          <Button disabled={busy || disabled || unavailable || !count || !loaded || !!error} onClick={() => preview && split(preview.digest, ids)}>
            <Scissors aria-hidden />{t("shots_grid_split", { count })}
          </Button>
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
