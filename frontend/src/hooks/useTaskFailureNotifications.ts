import { useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import { selectRecentTasks, useTasksStore } from "@/stores/tasks-store";
import { useProjectsStore } from "@/stores/projects-store";
import { useAppStore } from "@/stores/app-store";
import { onNextLocationSnapshot, useItemLocationsStore } from "@/stores/item-locations-store";
import { episodeNumberFromTaskResource, buildTaskTarget, describeTaskFailure } from "@/utils/tasks/task-target";
import { episodeDisplayName } from "@/utils/episode-display";
import { findEpisodeItem, isLocatableItemId } from "@/utils/episode-item";
import {
  parseReferenceAuthoringPartial,
} from "@/utils/prompt-authoring-partial";
import type { TaskItem, TaskStatus } from "@/types";

export function useTaskFailureNotifications(projectName?: string | null): void {
  const { t } = useTranslation(["dashboard", "errors"]);
  const tRef = useRef(t);
  useEffect(() => {
    tRef.current = t;
  }, [t]);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    let prev = new Map<string, TaskStatus>();
    let seeded = false;

    const process = (state: ReturnType<typeof useTasksStore.getState>) => {
      if (!state.connected || state.refreshScope?.projectName !== projectName) return;
      const tasks = selectRecentTasks(state);
      const next = new Map<string, TaskStatus>();
      const { currentProjectData, currentScripts } = useProjectsStore.getState();
      const pending = new Map<string, TaskItem>();
      for (const tk of tasks) {
        if (tk.project_name !== projectName || tk.batch_id) continue;
        const before = prev.get(tk.task_id);
        const notify = before === undefined ? seeded : before !== tk.status;
        if (notify && tk.status === "succeeded" && tk.result?.target_deleted === true) {
          useAppStore.getState().pushNotification(tRef.current("task_target_deleted"), "warning");
        }
        if (notify && tk.status === "succeeded") {
          const partial = parseReferenceAuthoringPartial(tk);
          if (partial) {
            const episodeNum = episodeNumberFromTaskResource(tk.resource_id);
            const episodeName =
              episodeNum !== null
                ? episodeDisplayName(currentProjectData?.episodes ?? [], episodeNum, tRef.current)
                : tk.resource_id;
            useAppStore.getState().pushNotification(
              tRef.current("prompt_authoring_partial_notification", {
                episode: episodeName,
                writtenCount: partial.writtenIds.length,
                failedCount: partial.failedUnits.length,
              }),
              "warning",
              episodeNum !== null
                ? {
                    target: {
                      kind: "shot",
                      shot_id: partial.failedUnits[0].unit_id,
                      episode_id: episodeNum,
                    },
                  }
                : undefined,
            );
          }
        }
        if (notify && tk.status === "failed") {
          const cached = projectName && useItemLocationsStore.getState().getLocation(projectName, tk.resource_id);
          const needsLookup =
            Boolean(projectName) &&
            typeof tk.position !== "number" &&
            !tk.resource_ref &&
            isLocatableItemId(tk.resource_id) &&
            !findEpisodeItem(currentScripts, tk.resource_id) &&
            (!cached || cached.status === "unloaded");
          const locations = projectName ? useItemLocationsStore.getState().locations : undefined;
          const text = describeTaskFailure(tRef.current, tk, currentProjectData, currentScripts, locations);
          if (text) {
            const id = useAppStore.getState().pushNotification(text, "error", {
              target: buildTaskTarget(tk, currentProjectData),
            });
            if (needsLookup) pending.set(id, tk);
          }
        }
        next.set(tk.task_id, tk.status);
      }
      prev = next;
      seeded = true;
      if (pending.size && projectName) {
        const locate = async () => {
          const store = useItemLocationsStore.getState();
          const revision = store.snapshotRevision;
          const ids = [...pending.values()].map((task) => task.resource_id);
          const locations = await store.locateNow(projectName, ids, signal);
          if (signal.aborted) return;
          const latestProjects = useProjectsStore.getState();
          for (const [id, task] of pending) {
            const location = locations.get(task.resource_id);
            if (!location || location.status === "unloaded") continue;
            const text = describeTaskFailure(
              tRef.current,
              task,
              latestProjects.currentProjectData,
              latestProjects.currentScripts,
              locations,
            );
            if (text) useAppStore.getState().updateNotificationText(id, text);
            pending.delete(id);
          }
          if (pending.size) onNextLocationSnapshot(projectName, revision, signal, () => void locate());
        };
        void locate();
      }
    };

    process(useTasksStore.getState());
    const unsubscribe = useTasksStore.subscribe((state, prevState) => {
      if (
        state.rowsById === prevState.rowsById &&
        state.recentTaskIds === prevState.recentTaskIds &&
        state.connected === prevState.connected &&
        state.refreshScope === prevState.refreshScope
      ) {
        return;
      }
      process(state);
    });

    return () => {
      unsubscribe();
      controller.abort();
    };
  }, [projectName]);
}
