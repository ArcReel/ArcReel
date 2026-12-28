import { useTranslation } from "react-i18next";
import { API } from "@/api";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { useAppStore } from "@/stores/app-store";
import { isResourceBusy, useActiveResourceIds } from "@/stores/tasks-store";
import { errMsg } from "@/utils/async";
import { StaleBasisBanner } from "../shared/StaleBasisBanner";
import { useStudio } from "../studio-context";
import type { ShotFacts } from "./episode-shots";

export function ShotStaleBanner({ shot, disabled, dirty, onRefresh, onKeepingChange }: {
  shot: ShotFacts;
  disabled: boolean;
  dirty: boolean;
  onRefresh?: () => void;
  onKeepingChange: (keeping: boolean) => void;
}) {
  const { t } = useTranslation("dashboard");
  const { location: { project, episode } } = useStudio();
  const { task, status, id } = shot;
  const diff = status?.storyboard_stale_diff;
  const busy = task?.status === "queued" || task?.status === "running";
  const generating = useActiveResourceIds("storyboard", project).has(id);
  const stale = !!shot.image && status?.storyboard_status === "stale";

  if (!stale) return null;

  const keep = async (token: string) => {
    if (!episode || isResourceBusy("storyboard", project, id)) return false;
    onKeepingChange(true);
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
    } finally {
      onKeepingChange(false);
    }
  };

  return (
    <StaleBasisBanner key={JSON.stringify([project, episode, id, diff?.keep_token])}
      project={project} name={id} diff={diff}
      disabled={disabled || busy || generating} dirty={dirty} onKeep={keep} />
  );
}
