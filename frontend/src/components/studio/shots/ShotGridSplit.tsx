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

/** 本集联合图：随项目刷新重读，只在需要时（镜头缺图）请求。 */
function useEpisodeGrids(enabled: boolean) {
  const { location } = useStudio();
  const project = location.project;
  const revision = useProjectsStore((s) => s.projectSnapshotRevisions[project] ?? 0);
  const [grids, setGrids] = useState<{ key: string; list: GridGeneration[] } | null>(null);
  const key = `${project}::${location.episode}::${revision}`;
  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    API.listGrids(project, { signal: controller.signal })
      .then((list) => {
        if (!controller.signal.aborted) setGrids({ key, list: list.filter((grid) => grid.episode === location.episode) });
      })
      .catch(() => undefined);
    return () => controller.abort();
  }, [enabled, key, location.episode, project]);
  return grids?.key === key ? grids.list : [];
}

/**
 * 旧项目留下的待切分联合图：切分会写入整组镜头，先列出全部作用对象和已有分镜图的镜头，再由作者确认。
 */
export function ShotGridSplit({ shot, shots, disabled }: { shot: ShotFacts; shots: ShotFacts[]; disabled: boolean }) {
  const { t } = useTranslation(["dashboard", "common"]);
  const { location } = useStudio();
  const grids = useEpisodeGrids(true);
  const grid = grids.find((item) => item.status === "completed" && !item.split_at && item.scene_ids.includes(shot.id));
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  if (!grid) return null;
  const members = grid.scene_ids.map((id) => ({ id, existing: !!shots.find((item) => item.id === id)?.image, present: shots.some((item) => item.id === id) }));
  const split = async () => {
    setBusy(true);
    try {
      const result = await API.splitGrid(location.project, grid.id);
      setOpen(false);
      await refreshAfterWrite(location.project, t, { scope: { episodes: [grid.episode] } });
      useAppStore.getState().pushToast(t("shots_grid_split_done", { ids: result.updated_scene_ids.join(t("shots_id_separator")) }), "success");
    } catch (error) {
      useAppStore.getState().pushToast(errMsg(error), "error");
    } finally {
      setBusy(false);
    }
  };
  return (
    <div data-testid="shot-grid-pending" className="mb-3 space-y-2 rounded-lg border border-border p-3 text-sm">
      <p className="flex items-center gap-1.5 font-medium"><LayoutGrid aria-hidden className="size-4" />{t("shots_grid_pending")}</p>
      <p className="text-muted-foreground wrap-anywhere">{t("shots_grid_members", { ids: grid.scene_ids.join(t("shots_id_separator")) })}</p>
      <Button size="sm" variant="outline" disabled={disabled} onClick={() => setOpen(true)}>{t("shots_grid_review")}</Button>
      {open && (
        <Dialog open onOpenChange={(next) => { if (!next && !busy) setOpen(false); }}>
          <DialogContent size="lg">
            <DialogHeader><DialogTitle>{t("shots_grid_review")}</DialogTitle></DialogHeader>
            <DialogBody>
              <div className="space-y-3">
              {grid.grid_image_path && (
                <img className="max-h-[50dvh] w-full rounded-lg bg-muted object-contain"
                  src={API.getFileUrl(location.project, grid.grid_image_path, grid.created_at)} alt={t("shots_grid_pending")} />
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
              <Button disabled={busy} onClick={() => void split()}>
                <Scissors aria-hidden />{t("shots_grid_split", { count: members.length })}
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      )}
    </div>
  );
}
