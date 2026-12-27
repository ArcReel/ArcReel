import { useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Clock } from "lucide-react";
import { API } from "@/api";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { Button } from "@/components/ui/button";
import { Dialog, DialogBody, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { useAppStore } from "@/stores/app-store";
import type { StaleBasisDiff } from "@/types";
import { errMsg } from "@/utils/async";
import { useActiveResourceIds } from "@/stores/tasks-store";
import { MediaDecisionActions } from "../shared/MediaDecisionActions";
import { useStudio } from "../studio-context";
import type { ShotFacts } from "./episode-shots";

interface DecisionProps {
  disabled: boolean;
  dirty: boolean;
  children: (writing: boolean) => ReactNode;
}

export function ShotStaleNotice({ shot, disabled, dirty, onRefresh, children }: DecisionProps & {
  shot: ShotFacts;
  onRefresh?: () => void;
}) {
  const { t } = useTranslation("dashboard");
  const { location: { project, episode } } = useStudio();
  const { task, status, id } = shot;
  const diff = status?.storyboard_stale_diff;
  const busy = task?.status === "queued" || task?.status === "running";
  const generating = useActiveResourceIds("storyboard", project).has(id);
  const stale = !!shot.image && status?.storyboard_status === "stale";

  if (!stale) return <MediaDecisionActions>{children(false)}</MediaDecisionActions>;

  const keep = async (token: string) => {
    if (!episode) return false;
    try {
      await API.keepStoryboardImage(project, { episode_id: episode, unit_id: id, keep_token: token });
      const refreshed = await refreshAfterWrite(project, t, { scope: { episodes: [episode] } });
      onRefresh?.();
      if (refreshed !== "failed") {
        useAppStore.getState().pushToast(t("shots_keep_success"), "success");
      }
      return true;
    } catch (error) {
      useAppStore.getState().pushToast(errMsg(error), "error");
      onRefresh?.();
      void refreshAfterWrite(project, t, { scope: { episodes: [episode] } });
      return false;
    }
  };

  return (
    <StaleImageNotice key={JSON.stringify([project, episode, id, diff?.keep_token])}
      project={project} name={id} diff={diff} image={shot.image}
      disabled={disabled || busy || generating} dirty={dirty} onKeep={keep}>
      {children}
    </StaleImageNotice>
  );
}

interface StaleImageNoticeProps extends DecisionProps {
  project: string;
  name: string;
  diff?: Partial<StaleBasisDiff> | null;
  image?: string | null;
  onKeep: (token: string) => Promise<boolean>;
  sheet?: boolean;
}

export function StaleImageNotice({ project, name, diff, image, disabled, dirty, onKeep, sheet, children }: StaleImageNoticeProps) {
  const { t } = useTranslation(["dashboard", "assets"]);
  const [comparing, setComparing] = useState(false);
  const [writing, setWriting] = useState(false);
  const snapshot = diff?.snapshot ?? image;
  const title = diff?.reasons?.map((reason) => reason === "description_changed"
    ? t("assets:gallery_marker.description")
    : t(`dashboard:shots_${reason}`)).join(" · ") || t("shots_stale");

  const keepDisabled = disabled || dirty || writing;
  const keep = async () => {
    if (keepDisabled || !diff?.keep_token) return;
    setWriting(true);
    try {
      if (await onKeep(diff.keep_token)) setComparing(false);
    } finally {
      setWriting(false);
    }
  };

  const hint = dirty ? t("shot_detail_save_first") : undefined;
  const keepButton = diff?.keep_token && (
    <span className="block" title={hint}>
      <Button variant="outline" className="h-auto min-h-9 w-full whitespace-normal wrap-anywhere"
        title={hint} disabled={keepDisabled} onClick={() => void keep()}>
        {t("shots_keep")}
      </Button>
    </span>
  );

  const notice = (
    <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
      <span className="inline-flex min-w-0 items-center gap-1.5 font-medium text-foreground">
        <Clock aria-hidden className="size-3.5 shrink-0 text-warn" />
        <span className="wrap-anywhere">{title}</span>
      </span>
      {diff && snapshot && (
        <Button size="xs" variant="ghost" className="ml-auto h-auto min-h-6 max-w-full rounded-full px-2 text-xs whitespace-normal text-muted-foreground hover:text-foreground"
          onClick={() => setComparing(true)}>
          {t("shots_changes")}
        </Button>
      )}
    </div>
  );

  return (
    <>
      <MediaDecisionActions notice={notice} freeAction={keepButton}>
        {children(writing)}
      </MediaDecisionActions>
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
