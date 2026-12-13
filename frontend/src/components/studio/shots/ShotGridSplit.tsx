import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { LayoutGrid, Scissors } from "lucide-react";
import { API } from "@/api";
import { refreshAfterWrite } from "@/components/canvas/shared/refreshAfterWrite";
import { Button } from "@/components/ui/button";
import {
  Dialog, DialogBody, DialogClose, DialogContent, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import type { GridGeneration } from "@/types/generation/grid";
import { errMsg } from "@/utils/async";
import { useStudio } from "../studio-context";
import type { ShotFacts } from "./episode-shots";

/** 本集联合图：随项目刷新重读，按服务端列表顺序返回。 */
export function useEpisodeGrids() {
  const { location } = useStudio();
  const project = location.project;
  const revision = useProjectsStore((s) => s.projectSnapshotRevisions[project] ?? 0);
  const [grids, setGrids] = useState<{ key: string; list: GridGeneration[] } | null>(null);
  const key = `${project}::${location.episode}::${revision}`;
  useEffect(() => {
    const controller = new AbortController();
    API.listGrids(project, { signal: controller.signal })
      .then((list) => {
        if (!controller.signal.aborted) setGrids({ key, list: list.filter((grid) => grid.episode === location.episode) });
      })
      .catch(() => undefined);
    return () => controller.abort();
  }, [key, location.episode, project]);
  return grids?.key === key ? grids.list : [];
}

/**
 * 可审阅的联合图：已完成、最新一版尚未切分且包含该镜。镜头已有分镜图时，只有联合图文件比当前分镜图新才提示，
 * 作者之后换过、恢复过或切分过的单镜图不会被旧联合图反复打扰。比较的是项目快照里同一文件系统的写入时间。
 */
export function reviewableGrids(grids: GridGeneration[], shot: ShotFacts, fingerprint: (path: string) => number | null) {
  const current = shot.image ? fingerprint(shot.image) : null;
  return grids.filter((grid) => {
    if (grid.status !== "completed" || grid.split_at || !grid.grid_image_path || !grid.scene_ids.includes(shot.id)) return false;
    if (!shot.image) return true;
    const composite = fingerprint(grid.grid_image_path);
    return current === null || composite === null || composite > current;
  });
}

/**
 * 待审阅的联合图：切分会写入整组镜头，先列出作用对象和已有分镜图的镜头，再由作者确认。
 * 对话框锁定打开时的那一张，列表刷新也不会悄悄换成另一张。
 */
export function ShotGridSplit({ shot, shots, disabled }: { shot: ShotFacts; shots: ShotFacts[]; disabled: boolean }) {
  const { t } = useTranslation(["dashboard", "common"]);
  const { location } = useStudio();
  const fingerprint = useProjectsStore((s) => s.getAssetFingerprint);
  const grids = reviewableGrids(useEpisodeGrids(), shot, fingerprint);
  // 打开时连同图片地址一起锁定：对话框里看到的就是确认后要切的那一版。
  const [opened, setOpened] = useState<{ grid: GridGeneration; src: string | null } | null>(null);
  const open = opened?.grid ?? null;
  const setOpen = (grid: GridGeneration | null) => setOpened(grid && {
    grid,
    src: grid.grid_image_path ? API.getFileUrl(location.project, grid.grid_image_path, fingerprint(grid.grid_image_path) ?? grid.created_at) : null,
  });
  const [busy, setBusy] = useState(false);
  if (!grids.length && !open) return null;
  const split = async (grid: GridGeneration) => {
    setBusy(true);
    try {
      const result = await API.splitGrid(location.project, grid.id);
      setOpen(null);
      // 写后刷新门控：刷新成功才报告完成，失败时由刷新提示接管。
      const refreshed = await refreshAfterWrite(location.project, t, { scope: { episodes: [grid.episode] } });
      if (refreshed === "success") {
        useAppStore.getState().pushToast(t("shots_grid_split_done", { ids: result.updated_scene_ids.join(t("shots_id_separator")) }), "success");
      }
    } catch (error) {
      useAppStore.getState().pushToast(errMsg(error), "error");
    } finally {
      setBusy(false);
    }
  };
  const members = open
    ? open.scene_ids.map((id) => ({ id, existing: !!shots.find((item) => item.id === id)?.image, present: shots.some((item) => item.id === id) }))
    : [];
  return (
    <div data-testid="shot-grid-pending" className="mb-3 space-y-2 rounded-lg border border-border p-3 text-sm">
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
            <Button size="sm" variant="outline" disabled={disabled || busy} onClick={() => setOpen(grid)}>{t("shots_grid_review")}</Button>
          </li>
        ))}
      </ul>
      {open && (
        <Dialog open onOpenChange={(next) => { if (!next && !busy) setOpen(null); }}>
          <DialogContent size="lg">
            <DialogHeader><DialogTitle>{t("shots_grid_review")}</DialogTitle></DialogHeader>
            <DialogBody>
              <div className="space-y-3">
              {opened?.src && (
                <img className="max-h-[50dvh] w-full rounded-lg bg-muted object-contain" src={opened.src} alt={t("shots_grid_pending")} />
              )}
              <p>{t("shots_grid_split_scope", { count: members.length })}</p>
              <ul className="flex flex-wrap gap-1.5">
                {members.map((member) => (
                  <li key={member.id} className="rounded-md border border-border px-2 py-0.5 font-mono text-xs">
                    {member.id}
                    {!member.present ? ` · ${t("shots_grid_member_gone")}` : member.existing ? ` · ${t("shots_grid_member_new_version")}` : ""}
                  </li>
                ))}
              </ul>
              </div>
            </DialogBody>
            <DialogFooter>
              <DialogClose render={<Button variant="outline" disabled={busy} />}>{t("common:cancel")}</DialogClose>
              <Button disabled={busy || disabled} onClick={() => void split(open)}>
                <Scissors aria-hidden />{t("shots_grid_split", { count: members.length })}
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      )}
    </div>
  );
}
