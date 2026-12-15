import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Clock } from "lucide-react";
import { API } from "@/api";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { Button } from "@/components/ui/button";
import { Dialog, DialogBody, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { useAppStore } from "@/stores/app-store";
import { errMsg } from "@/utils/async";
import { useStudio } from "../studio-context";
import type { ShotFacts } from "./episode-shots";

/** 分镜图过期闭环：收口在分镜图卡片内部，主按钮留在「更新分镜图」，此处仅提供查看改动与保留当前图。 */
export function ShotStaleNotice({ shot, disabled, onRefresh }: { shot: ShotFacts; disabled: boolean; onRefresh?: () => void }) {
  const { t } = useTranslation("dashboard");
  const { location: { project, episode } } = useStudio();
  const [writingId, setWritingId] = useState<string>();
  const [comparing, setComparing] = useState<string>();
  const { task, status, id } = shot;
  const diff = status?.storyboard_stale_diff;
  const busy = task?.status === "queued" || task?.status === "running";
  const stale = !!shot.image && status?.storyboard_status === "stale" && !busy;
  const writing = writingId === id;

  if (!stale) return null;

  const keep = async () => {
    if (!episode || !diff?.keep_token) return;
    setWritingId(id);
    try {
      await API.keepStoryboardImage(project, { episode_id: episode, unit_id: id, keep_token: diff.keep_token });
      const refreshed = await refreshAfterWrite(project, t, { scope: { episodes: [episode] } });
      onRefresh?.();
      if (refreshed !== "failed") {
        setComparing((current) => (current === id ? undefined : current));
        useAppStore.getState().pushToast(t("shots_keep_success"), "success");
      }
    } catch (error) {
      useAppStore.getState().pushToast(errMsg(error), "error");
      // CAS 冲突等场景立即回拉最新快照与 token，避免继续提交失效凭证。
      onRefresh?.();
      void refreshAfterWrite(project, t, { scope: { episodes: [episode] } });
    } finally {
      setWritingId((current) => (current === id ? undefined : current));
    }
  };

  const title = diff?.prompt_changed
    ? t("shots_prompt_changed")
    : diff?.reasons.length
      ? diff.reasons.map((r) => t(`shots_${r}`)).join(" · ")
      : t("shots_stale");

  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-1 rounded-xl bg-warn/10 px-2.5 py-1.5 text-xs">
        <span className="inline-flex min-w-0 items-center gap-1.5 font-medium text-foreground">
          <Clock aria-hidden className="size-3.5 shrink-0 text-warn" />
          <span className="truncate">{title}</span>
        </span>
        <div className="ml-auto flex shrink-0 items-center gap-1">
          {diff && (
            <Button size="xs" variant="ghost" className="h-6 rounded-full px-2 text-xs text-muted-foreground hover:text-foreground"
              onClick={() => setComparing(id)}>
              {t("shots_changes")}
            </Button>
          )}
          {diff?.keep_token && (
            <Button size="xs" variant="outline" className="h-6 rounded-full px-2 text-xs"
              disabled={disabled || writing} onClick={() => void keep()}>
              {t("shots_keep")}
            </Button>
          )}
        </div>
      </div>
      {diff && (
        <Dialog open={comparing === id} onOpenChange={(open) => setComparing(open ? id : undefined)}>
          <DialogContent size="lg" className="glass-surface">
            <DialogHeader><DialogTitle>{id} · {t("shots_changes")}</DialogTitle></DialogHeader>
            <DialogBody className="grid grid-cols-[36%_1fr] gap-5">
              <img src={API.getFileUrl(project, diff.snapshot ?? shot.image!, null)} alt={id}
                className="surface-media max-h-[55vh] w-full rounded-xl object-contain" />
              <div className="space-y-3 wrap-anywhere">
                <p className="text-xs text-warn">{diff.reasons.map((r) => t(`shots_${r}`)).join(" · ")}</p>
                <b>{t("shots_generated_prompt")}</b>
                <p className="whitespace-pre-wrap text-muted-foreground">{diff.generated_prompt ?? "—"}</p>
                <b>{t("shots_current_prompt")}</b>
                <p className="whitespace-pre-wrap">{diff.current_prompt ?? "—"}</p>
                {diff.keep_token && (
                  <Button size="sm" variant="outline" disabled={disabled || writing} onClick={() => void keep()}>
                    {t("shots_keep")}
                  </Button>
                )}
              </div>
            </DialogBody>
          </DialogContent>
        </Dialog>
      )}
    </>
  );
}
