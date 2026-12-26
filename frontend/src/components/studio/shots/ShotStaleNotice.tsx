import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Clock } from "lucide-react";
import { API } from "@/api";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { Button } from "@/components/ui/button";
import { Dialog, DialogBody, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { useAppStore } from "@/stores/app-store";
import type { StaleBasisDiff } from "@/types";
import { errMsg } from "@/utils/async";
import { useStudio } from "../studio-context";
import type { ShotFacts } from "./episode-shots";

export function ShotStaleNotice({ shot, disabled, onRefresh }: { shot: ShotFacts; disabled: boolean; onRefresh?: () => void }) {
  const { t } = useTranslation("dashboard");
  const { location: { project, episode } } = useStudio();
  const { task, status, id } = shot;
  const diff = status?.storyboard_stale_diff;
  const busy = task?.status === "queued" || task?.status === "running";
  const stale = !!shot.image && status?.storyboard_status === "stale" && !busy;

  if (!stale) return null;

  const keep = async (token: string) => {
    if (!episode) return;
    try {
      await API.keepStoryboardImage(project, { episode_id: episode, unit_id: id, keep_token: token });
      const refreshed = await refreshAfterWrite(project, t, { scope: { episodes: [episode] } });
      onRefresh?.();
      if (refreshed !== "failed") {
        useAppStore.getState().pushToast(t("shots_keep_success"), "success");
      }
    } catch (error) {
      useAppStore.getState().pushToast(errMsg(error), "error");
      onRefresh?.();
      void refreshAfterWrite(project, t, { scope: { episodes: [episode] } });
    }
  };

  return (
    <StaleImageNotice key={JSON.stringify([project, episode, id, diff?.keep_token])}
      project={project} name={id} diff={diff} image={shot.image} disabled={disabled} onKeep={keep} />
  );
}

interface StaleImageNoticeProps {
  project: string;
  name: string;
  diff?: Partial<StaleBasisDiff> | null;
  image?: string | null;
  disabled: boolean;
  onKeep: (token: string) => Promise<void>;
  sheet?: boolean;
}

export function StaleImageNotice({ project, name, diff, image, disabled, onKeep, sheet }: StaleImageNoticeProps) {
  const { t } = useTranslation(["dashboard", "assets"]);
  const [comparing, setComparing] = useState(false);
  const [writing, setWriting] = useState(false);
  const snapshot = diff?.snapshot ?? image;
  const title = diff?.reasons?.map((reason) => reason === "description_changed"
    ? t("assets:gallery_marker.description")
    : t(`dashboard:shots_${reason}`)).join(" · ") || t("shots_stale");

  const keep = async () => {
    if (writing || disabled || !diff?.keep_token) return;
    setWriting(true);
    try {
      await onKeep(diff.keep_token);
      setComparing(false);
    } finally {
      setWriting(false);
    }
  };

  const keepButton = diff?.keep_token && (
    <Button size="xs" variant="outline" className="h-6 rounded-full px-2 text-xs"
      disabled={disabled || writing} onClick={() => void keep()}>
      {t("shots_keep")}
    </Button>
  );

  return (
    <>
      <div className="flex w-full flex-wrap items-center justify-between gap-x-2 gap-y-1 rounded-xl bg-warn/10 px-2.5 py-1.5 text-xs">
        <span className="inline-flex min-w-0 items-center gap-1.5 font-medium text-foreground">
          <Clock aria-hidden className="size-3.5 shrink-0 text-warn" />
          <span className="truncate">{title}</span>
        </span>
        <div className="ml-auto flex shrink-0 items-center gap-1">
          {diff && snapshot && (
            <Button size="xs" variant="ghost" className="h-6 rounded-full px-2 text-xs text-muted-foreground hover:text-foreground"
              onClick={() => setComparing(true)}>
              {t("shots_changes")}
            </Button>
          )}
          {keepButton}
        </div>
      </div>
      {diff && snapshot && (
        <Dialog open={comparing} onOpenChange={setComparing}>
          <DialogContent size="lg" className="glass-surface">
            <DialogHeader><DialogTitle>{name} · {t("shots_changes")}</DialogTitle></DialogHeader>
            <DialogBody className="grid gap-5 sm:grid-cols-[36%_1fr]">
              <img src={API.getFileUrl(project, snapshot, diff.keep_token ?? null)} alt={name}
                className="surface-media max-h-[55vh] w-full rounded-xl object-contain" />
              <div className="space-y-3 wrap-anywhere">
                <p className="text-xs text-muted-foreground">{title}</p>
                <b>{sheet ? t("assets:sheet_previous_description") : t("shots_generated_prompt")}</b>
                <p className="whitespace-pre-wrap text-muted-foreground">{diff.previous_text ?? "—"}</p>
                <b>{sheet ? t("assets:sheet_current_description") : t("shots_current_prompt")}</b>
                <p className="whitespace-pre-wrap">{diff.current_text ?? "—"}</p>
                {keepButton}
              </div>
            </DialogBody>
          </DialogContent>
        </Dialog>
      )}
    </>
  );
}
