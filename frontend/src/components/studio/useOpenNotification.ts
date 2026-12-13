import { useCallback, useLayoutEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import { episodesApi } from "@/api/episodes";
import { useConfirmLeave } from "@/components/shared/edit-unit/LeaveGuard";
import { isDemoProject } from "@/onboarding/demo-project";
import { useAppStore } from "@/stores/app-store";
import { normalizeScriptFile, useProjectsStore } from "@/stores/projects-store";
import type { FocusTarget } from "@/types";
import { errMsg } from "@/utils/async";
import { splitDerivativeReference } from "@/utils/reference-mentions";
import { identity, kindOf, rows } from "./script/content";
import { isFiltered, shotsViewKey, type ShotsView } from "./shots/episode-shots";
import type { StudioContextValue } from "./studio-context";
import { buildStudioPath, resolveStudioFocus, type StudioLocation } from "./studio-location";
import { useStudioStore } from "./studio-store";

/** 只有组级联合图通知需要在集目标上指定阶段，普通集通知沿用当前阶段。 */
export type NotificationTarget = FocusTarget & { stage?: "shots" };

/** 只在点击时校验目标。等待另一集的脚本时，后一次操作或离开原地址取消本次定位。 */
export function useOpenNotification(location: StudioLocation, openFocus: StudioContextValue["openFocus"]) {
  const { t } = useTranslation("dashboard");
  const confirmLeave = useConfirmLeave();
  const request = useRef<AbortController | null>(null);
  useLayoutEffect(() => () => request.current?.abort(), [location]);

  const locate = useCallback(async (target: NotificationTarget) => {
    request.current?.abort();
    request.current = new AbortController();
    const { signal } = request.current;
    const { currentProjectName, currentProjectData: project, currentScripts } = useProjectsStore.getState();
    if (!project || currentProjectName !== location.project) return;
    const gone = () => useAppStore.getState().pushToast(t("studio_target_gone"), "warning");
    if ("episode_id" in target) {
      const episode = project.episodes.find((e) => e.episode === target.episode_id);
      if (!episode) return gone();
      if (target.kind === "shot") {
        const file = normalizeScriptFile(episode.script_file);
        if (!file) return gone();
        let script = currentScripts[file];
        if (!isDemoProject(location.project) && (!script || target.episode_id !== location.episode)) {
          try {
            const result = await episodesApi.getScript(location.project, file, { speculative: true, signal });
            if (signal.aborted) return;
            if (!result) return gone();
            script = result.script;
          } catch (error) {
            if (!signal.aborted) useAppStore.getState().pushToast(errMsg(error), "warning");
            return;
          }
        }
        const kind = kindOf(project, script);
        if (script && (script.episode !== target.episode_id || !rows(script, kind).some((row) => identity(row, kind) === target.shot_id))) {
          return gone();
        }
      }
    } else if (target.kind === "asset") {
      const [owner, look] = splitDerivativeReference(target.asset_id);
      const assets = project[`${target.asset_type}s`];
      if (!assets || !Object.hasOwn(assets, owner) || (look && !Object.hasOwn(project.characters[owner]?.derivatives ?? {}, look))) return gone();
    }
    const href = buildStudioPath(location);
    const destination = resolveStudioFocus(target, location);
    if (target.stage) destination.stage = target.stage;
    const same = buildStudioPath(destination) === href;
    const show = () => {
      if (signal.aborted) return;
      const store = useStudioStore.getState();
      const key = target.kind === "shot" ? shotsViewKey(target.episode_id) : null;
      const view = key ? store.viewState[key] as ShotsView | undefined : undefined;
      const reveal = view && (view.grid || isFiltered(view));
      if (same && reveal) store.pushReturnPoint(href);
      openFocus(target, target.stage);
      if (key && reveal) store.setViewState(key, { ...view, grid: false, selecting: false, picked: [], filter: "all", query: "" });
    };
    if (same) show();
    else confirmLeave(show);
  }, [location, openFocus, confirmLeave, t]);
  return useCallback((target: FocusTarget) => { void locate(target); }, [locate]);
}
