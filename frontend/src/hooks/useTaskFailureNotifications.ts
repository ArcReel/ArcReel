import { useShallow } from "zustand/react/shallow";
import { useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import { selectRecentTasks, useTasksStore } from "@/stores/tasks-store";
import { useProjectsStore } from "@/stores/projects-store";
import { useAppStore } from "@/stores/app-store";
import { onNextLocationSnapshot, useItemLocationsStore } from "@/stores/item-locations-store";
import { suppressedAssetSheetTaskIds, useAssetSheetBatchStore } from "@/stores/asset-sheet-batch-store";
import { episodeNumberFromTaskResource, buildTaskTarget, describeTaskFailure } from "@/utils/tasks/task-target";
import { episodeDisplayName } from "@/utils/episode-display";
import { findEpisodeItem, isLocatableItemId } from "@/utils/episode-item";
import {
  parseReferenceAuthoringPartial,
} from "@/utils/prompt-authoring-partial";
import type { TaskItem, TaskStatus } from "@/types";

export function useTaskFailureNotifications(projectName?: string | null, batchesHandled = false): void {
  const { t } = useTranslation(["dashboard", "errors"]);
  const tRef = useRef(t);
  useEffect(() => {
    tRef.current = t;
  }, [t]);

  const tasks = useTasksStore(useShallow(selectRecentTasks));
  const connected = useTasksStore((s) => s.connected);
  const projectData = useProjectsStore((s) => s.currentProjectData);
  const projectDataRef = useRef(projectData);
  useEffect(() => {
    projectDataRef.current = projectData;
  }, [projectData]);

  const prevStatusRef = useRef<Map<string, TaskStatus>>(new Map());
  const seededRef = useRef(false);
  const lastSeenProjectNameRef = useRef<string | null | undefined>(projectName);
  const requestScope = useRef<AbortController | null>(null);

  useEffect(() => {
    prevStatusRef.current = new Map();
    seededRef.current = false;
    const controller = new AbortController();
    requestScope.current = controller;
    return () => controller.abort();
  }, [projectName]);

  useEffect(() => {
    const isTransitionCommit = lastSeenProjectNameRef.current !== projectName;
    lastSeenProjectNameRef.current = projectName;
    const taskState = useTasksStore.getState();
    useAssetSheetBatchStore.getState().pruneSuppression(projectName, taskState.recentTaskIds);
    if (!connected) return;
    const suppressed = suppressedAssetSheetTaskIds(projectName);
    const prev = prevStatusRef.current;
    const next = new Map<string, TaskStatus>();
    const seeded = seededRef.current;
    const currentScripts = useProjectsStore.getState().currentScripts;
    const pending = new Map<string, TaskItem>();
    for (const tk of tasks) {
      if (tk.project_name !== projectName || (batchesHandled && tk.batch_id)) continue;
      const before = prev.get(tk.task_id);
      const isNew = before === undefined ? seeded : before !== tk.status;
      const notify = isNew && !suppressed.has(tk.task_id);
      if (notify && tk.status === "succeeded" && tk.result?.target_deleted === true) {
        useAppStore.getState().pushNotification(tRef.current("task_target_deleted"), "warning");
      }
      if (notify && tk.status === "succeeded") {
        const partial = parseReferenceAuthoringPartial(tk);
        if (partial) {
          const episodeNum = episodeNumberFromTaskResource(tk.resource_id);
          const episodeName =
            episodeNum !== null
              ? episodeDisplayName(projectDataRef.current?.episodes ?? [], episodeNum, tRef.current)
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
        const text = describeTaskFailure(tRef.current, tk, projectDataRef.current, currentScripts, locations);
        if (text) {
          const id = useAppStore.getState().pushNotification(text, "error", {
            target: buildTaskTarget(tk, projectDataRef.current),
          });
          if (needsLookup) pending.set(id, tk);
        }
      }
      next.set(tk.task_id, tk.status);
    }
    prevStatusRef.current = next;
    if (!isTransitionCommit) {
      seededRef.current = true;
    }
    const signal = requestScope.current?.signal;
    if (pending.size && projectName && signal) {
      const locate = async () => {
        const store = useItemLocationsStore.getState();
        const revision = store.snapshotRevision;
        const ids = [...pending.values()].map((task) => task.resource_id);
        const locations = await store.locateNow(projectName, ids, signal);
        if (signal.aborted) return;
        for (const [id, task] of pending) {
          const location = locations.get(task.resource_id);
          if (!location || location.status === "unloaded") continue;
          const text = describeTaskFailure(tRef.current, task, projectDataRef.current,
            useProjectsStore.getState().currentScripts, locations);
          if (text) useAppStore.getState().updateNotificationText(id, text);
          pending.delete(id);
        }
        if (pending.size) onNextLocationSnapshot(projectName, revision, signal, () => void locate());
      };
      void locate();
    }
  }, [tasks, connected, projectName, batchesHandled]);
}
