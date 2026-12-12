import { episodeEditViewPath, WORKSPACE_ROUTE_EPISODES } from "@/app-routes";
import { useAppStore } from "@/stores/app-store";
import type { FocusTarget, WorkspaceFocusTargetInput } from "@/types";
import { LINK_CLIP_PARAM } from "@/utils/app-link";
import { episodeItemKind } from "@/utils/episode-item";
import { splitDerivativeReference } from "@/utils/reference-mentions";
import { assetNotificationTarget } from "@/utils/tasks/task-target";

/** Explicit user navigation inside the current project. Never called by refresh or SSE. */
export function openFocusTarget(
  target: FocusTarget,
  navigate: (route: string) => void,
): void {
  const app = useAppStore.getState();
  const scroll = (anchor: WorkspaceFocusTargetInput & { route: string }) => {
    navigate(anchor.route);
    app.triggerScrollTo(anchor);
  };

  switch (target.kind) {
    case "episode":
      return navigate(`/${WORKSPACE_ROUTE_EPISODES}/${target.episode_id}`);
    case "shot":
      return scroll({
        type: episodeItemKind(target.shot_id) === "unit" ? "reference_unit" : "segment",
        id: target.shot_id,
        route: `/${WORKSPACE_ROUTE_EPISODES}/${target.episode_id}`,
      });
    case "asset":
      return scroll(assetNotificationTarget(target.asset_type, splitDerivativeReference(target.asset_id)[0]));
    case "timeline":
    case "clip": {
      const path = episodeEditViewPath(target.episode_id, target.timeline_id);
      return navigate(target.kind === "clip" ? `${path}&${LINK_CLIP_PARAM}=${encodeURIComponent(target.clip_id)}` : path);
    }
    case "session":
    case "approval":
      app.requestAssistantFocus(target);
  }
}
