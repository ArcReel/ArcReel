import { useCallback, useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import { API } from "@/api";
import { isCurrentWindowChange } from "@/utils/projects/change-source";
import type { SseStreamHandle } from "@/utils/sse-stream";
import { useAppStore } from "@/stores/app-store";
import { useAssistantStore } from "@/stores/assistant-store";
import { useItemLocationsStore } from "@/stores/item-locations-store";
import {
  useProjectsStore,
  type ProjectRefreshScope,
  type RefreshProjectResult,
} from "@/stores/projects-store";
import { useTasksStore } from "@/stores/tasks-store";
import { errMsg } from "@/utils/async";
import type {
  ItemLocation,
  ProjectChange,
  ProjectChangeBatchPayload,
} from "@/types";
import { buildEntityRevisionKey } from "@/utils/projects/project-changes";

const REFERENCE_ASSET_ENTITY_TYPES: ReadonlySet<ProjectChange["entity_type"]> = new Set([
  "character",
  "scene",
  "prop",
  "product",
]);

const EPISODE_SCOPED_ENTITY_TYPES: ReadonlySet<ProjectChange["entity_type"]> = new Set([
  "segment",
  "drama_scene",
  "shot",
  "reference_unit",
  "grid",
]);

const SCRIPT_ITEM_ENTITY_TYPES: ReadonlySet<ProjectChange["entity_type"]> = new Set([
  "segment",
  "drama_scene",
  "shot",
  "reference_unit",
]);

function isTaskChange(change: ProjectChange): boolean {
  return change.entity_type === "task";
}

function isUsageRecordChange(change: ProjectChange): boolean {
  return change.entity_type === "usage_record";
}

function isTrashChange(change: ProjectChange): boolean {
  return change.entity_type === "trash";
}

function isDocumentHidden(): boolean {
  return typeof document !== "undefined" && document.visibilityState === "hidden";
}

function deriveRefreshScope(entityChanges: readonly ProjectChange[]): ProjectRefreshScope {
  const episodes = new Set<number>();
  let assets = false;
  let projectWide = false;

  for (const change of entityChanges) {
    if (REFERENCE_ASSET_ENTITY_TYPES.has(change.entity_type)) {
      assets = true;
      projectWide = true;
      continue;
    }
    if (change.entity_type === "episode") {
      if (change.action === "updated" && typeof change.episode === "number") {
        episodes.add(change.episode);
      } else {
        projectWide = true;
      }
      continue;
    }
    if (EPISODE_SCOPED_ENTITY_TYPES.has(change.entity_type) && typeof change.episode === "number") {
      episodes.add(change.episode);
      continue;
    }
    projectWide = true;
  }

  if (projectWide) {
    return { projectWide: true, assets };
  }
  return {
    episodes: [...episodes],
    assets: false,
    projectWide: false,
  };
}

function mergePendingScope(
  current: ProjectRefreshScope | null,
  incoming: ProjectRefreshScope,
): ProjectRefreshScope {
  if (!current) return incoming;
  if (current.projectWide || incoming.projectWide) {
    return { projectWide: true, assets: Boolean(current.assets || incoming.assets) };
  }
  const episodes = new Set([...(current.episodes ?? []), ...(incoming.episodes ?? [])]);
  return {
    episodes: [...episodes],
    assets: Boolean(current.assets || incoming.assets),
    projectWide: false,
  };
}

interface PendingHiddenSync {
  notifications: Array<() => void>;
  workspace: boolean;
  scope: ProjectRefreshScope | null;
  tasks: boolean;
  trash: boolean;
  grids: boolean;
  snapshotReady: boolean;
  invalidationKeys: Set<string>;
}

function emptyHiddenSync(): PendingHiddenSync {
  return {
    notifications: [],
    workspace: false,
    scope: null,
    tasks: false,
    trash: false,
    grids: false,
    snapshotReady: false,
    invalidationKeys: new Set(),
  };
}

export function useProjectEventsSSE(
  projectName: string | null,
  markChanges: (changes: ProjectChange[]) => void,
  onTerminal?: (taskIds: string[], gridReady?: ProjectChange[]) => void,
): void {
  const { t } = useTranslation("dashboard");
  const tRef = useRef(t);
  useEffect(() => {
    tRef.current = t;
  }, [t]);
  const invalidateEntities = useAppStore((s) => s.invalidateEntities);
  const pushNotification = useAppStore((s) => s.pushNotification);
  const clearWorkspaceNotifications = useAppStore((s) => s.clearWorkspaceNotifications);
  const sourceRef = useRef<SseStreamHandle | null>(null);
  const lastFingerprintRef = useRef<string | null>(null);
  const hiddenSyncRef = useRef<PendingHiddenSync | null>(null);

  const refreshProject = useCallback(
    async (scope: ProjectRefreshScope): Promise<RefreshProjectResult> => {
      if (!projectName) return "cancelled";
      let scriptCancelledAfterCommit = false;
      const pending = hiddenSyncRef.current;
      const retryWorkspace = pending?.workspace;
      const notifications = retryWorkspace ? pending.notifications.splice(0) : [];
      if (pending && retryWorkspace) {
        scope = mergePendingScope(pending.scope, scope);
        pending.scope = null;
        pending.workspace = false;
      }
      const result = await useProjectsStore.getState().refreshProject(projectName, {
        onScriptCancelledAfterCommit: () => { scriptCancelledAfterCommit = true; },
        scope,
        onError: (err) =>
          pushNotification(tRef.current("project_sync_failed", { message: errMsg(err) }), "warning"),
      });
      if (pending && retryWorkspace && hiddenSyncRef.current === pending) {
        if (result === "success" || scriptCancelledAfterCommit) {
          notifications.forEach((notify) => notify());
        } else {
          pending.scope = mergePendingScope(pending.scope, scope);
          pending.workspace = true;
          pending.notifications.unshift(...notifications);
        }
      }
      return scriptCancelledAfterCommit ? "success" : result;
    },
    [projectName, pushNotification],
  );

  useEffect(() => {
    lastFingerprintRef.current = null;
    hiddenSyncRef.current = emptyHiddenSync();
    clearWorkspaceNotifications();
    return () => {
      hiddenSyncRef.current = emptyHiddenSync();
      clearWorkspaceNotifications();
    };
  }, [clearWorkspaceNotifications, projectName]);

  useEffect(() => {
    if (!projectName || typeof document === "undefined") return;
    const onVisibilityChange = () => {
      if (document.visibilityState !== "visible") return;
      const pending = hiddenSyncRef.current ??= emptyHiddenSync();
      useItemLocationsStore.getState().resumePending(projectName);
      const hasPending =
        pending.workspace ||
        pending.tasks ||
        pending.trash ||
        pending.grids ||
        pending.snapshotReady ||
        pending.invalidationKeys.size > 0;
      if (!hasPending) return;
      const deferred = { ...pending };
      if (pending.workspace) void refreshProject(pending.scope ?? { projectWide: true, assets: true });
      Object.assign(pending, emptyHiddenSync());
      if (deferred.invalidationKeys.size > 0) {
        invalidateEntities([...deferred.invalidationKeys]);
      }
      if (deferred.trash) useAppStore.getState().invalidateTrash();
      if (deferred.grids) useAppStore.getState().invalidateGrids();
      if (deferred.snapshotReady) {
        useItemLocationsStore.getState().notifySnapshotReady(projectName, false);
      }
      if (deferred.tasks) void useTasksStore.getState().refreshTasks();
    };
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => document.removeEventListener("visibilitychange", onVisibilityChange);
  }, [invalidateEntities, projectName, refreshProject]);

  useEffect(() => {
    if (!projectName) return;
    let disposed = false;
    if (sourceRef.current) {
      sourceRef.current.close();
      sourceRef.current = null;
    }

    const source = API.openProjectEventStream({
      projectName,
      activeEpisode: () => {
        const active = useProjectsStore.getState().activeEpisodeScript;
        return active.projectName === projectName ? active.episode : null;
      },
      onSnapshot(payload) {
        if (disposed) return;
        useProjectsStore.getState().receiveScriptBaseline(projectName, payload.episode_script);
        const previousFingerprint = lastFingerprintRef.current;
        lastFingerprintRef.current = payload.fingerprint;
        // 网格记录不参与项目指纹。重连后即使指纹未变，也可能错过了网格完成事件。
        const reconnected = previousFingerprint !== null;
        const fingerprintChanged = Boolean(previousFingerprint && previousFingerprint !== payload.fingerprint);
        if (isDocumentHidden()) {
          const pending = hiddenSyncRef.current ??= emptyHiddenSync();
          pending.snapshotReady = true;
          if (fingerprintChanged) {
            useItemLocationsStore.getState().invalidateEpisodes(projectName);
            pending.workspace = true;
            pending.scope = mergePendingScope(pending.scope, { projectWide: true, assets: true });
          }
          if (reconnected) {
            pending.tasks = true;
            pending.trash = true;
            pending.grids = true;
          }
          useAssistantStore.getState().requestSessionResync(projectName, reconnected);
          return;
        }

        useItemLocationsStore.getState().notifySnapshotReady(projectName, fingerprintChanged);
        if (fingerprintChanged) {
          void refreshProject({ projectWide: true, assets: true });
        } else if (hiddenSyncRef.current?.scope) {
          void refreshProject(hiddenSyncRef.current.scope);
        }
        if (reconnected) {
          void useTasksStore.getState().refreshTasks();
          useAppStore.getState().invalidateTrash();
          useAppStore.getState().invalidateGrids();
          window.dispatchEvent(new CustomEvent("project-materials-change", { detail: projectName }));
        }
        useAssistantStore.getState().requestSessionResync(projectName, reconnected);
      },
      onTaskProgress(progress) {
        if (!disposed) useTasksStore.getState().receiveProgress(progress);
      },
      onChanges(payload: ProjectChangeBatchPayload) {
        if (disposed) return;
        lastFingerprintRef.current = payload.fingerprint;

        const taskChanges = payload.changes.filter(isTaskChange);
        if (taskChanges.some(c => c.task_type === "free_image" || c.task_type === "free_video")) {
          window.dispatchEvent(new CustomEvent("project-materials-change", { detail: projectName }));
        }
        const entityChanges = payload.changes.filter(
          (c) => !isTaskChange(c) && !isUsageRecordChange(c) && !isTrashChange(c),
        );
        const hasTrash = payload.changes.some(isTrashChange);

        const mergedFingerprints: Record<string, number> = {};
        const directLocations: ItemLocation[] = [];
        const structurallyChangedEpisodes = new Set<number>();
        for (const change of entityChanges) {
          if (change.asset_fingerprints) {
            Object.assign(mergedFingerprints, change.asset_fingerprints);
          }
          if (change.entity_type === "episode" && typeof change.episode === "number") {
            structurallyChangedEpisodes.add(change.episode);
          }
          if (SCRIPT_ITEM_ENTITY_TYPES.has(change.entity_type)) {
            if (change.position !== undefined) {
              directLocations.push({
                episode: change.episode ?? null,
                item_id: change.item_id ?? change.entity_id,
                position: change.position,
                status: change.location_status ?? (change.position !== null ? "found" : change.action === "deleted" ? "deleted" : "unloaded"),
              });
            }
            if ((change.action === "created" || change.action === "deleted") && typeof change.episode === "number") {
              structurallyChangedEpisodes.add(change.episode);
            }
          }
        }
        if (Object.keys(mergedFingerprints).length > 0) {
          useProjectsStore.getState().updateAssetFingerprints(mergedFingerprints);
        }
        if (structurallyChangedEpisodes.size > 0) {
          useItemLocationsStore.getState().invalidateEpisodes(projectName, [...structurallyChangedEpisodes]);
        }
        if (directLocations.length > 0) {
          useItemLocationsStore.getState().recordLocations(projectName, directLocations);
        }

        const invalidationKeys = entityChanges.map((change) =>
          buildEntityRevisionKey(change.entity_type, change.entity_id),
        );

        const hasGridEvent = entityChanges.some(
          (c) => c.action === "grid_ready" || c.action === "grid_split_done",
        );
        const refreshScope = entityChanges.length > 0 ? deriveRefreshScope(entityChanges) : null;

        if (taskChanges.length) onTerminal?.(taskChanges.map((change) => change.entity_id));

        const notifyChanges = entityChanges.length > 0 && !isCurrentWindowChange(payload.origin);
        const deliverNotifications = () => {
          if (disposed) return;
          // Worker 先广播联合图就绪。用任务回执区分按镜提交和整图重画，断线丢失终态事件也能补查。
          const gridTask = payload.origin.kind === "worker" && payload.origin.task_id;
          const gridReady = entityChanges.filter((c) => c.action === "grid_ready");
          if (gridTask && onTerminal && gridReady.length) {
            onTerminal([gridTask], gridReady);
            const rest = entityChanges.filter((c) => c.action !== "grid_ready");
            if (rest.length) markChanges(rest);
            return;
          }
          markChanges(entityChanges);
        };

        if (isDocumentHidden()) {
          const pending = hiddenSyncRef.current ??= emptyHiddenSync();
          for (const key of invalidationKeys) pending.invalidationKeys.add(key);
          if (hasTrash) pending.trash = true;
          if (taskChanges.length > 0) pending.tasks = true;
          if (hasGridEvent) pending.grids = true;
          if (refreshScope) {
            pending.workspace = true;
            if (notifyChanges) pending.notifications.push(deliverNotifications);
            pending.scope = mergePendingScope(pending.scope, refreshScope);
          }
          return;
        }

        if (hasTrash) {
          useAppStore.getState().invalidateTrash();
        }
        if (invalidationKeys.length > 0) {
          invalidateEntities(invalidationKeys);
        }

        if (taskChanges.length > 0) {
          void useTasksStore.getState().refreshTasks();
        }

        if (refreshScope) {
          void refreshProject(refreshScope).then((result) => {
            if (disposed || !notifyChanges || result !== "success") return;
            deliverNotifications();
          });
        }

        if (hasGridEvent) {
          useAppStore.getState().invalidateGrids();
        }
      },
      onAssistantSessionActivity(payload) {
        if (disposed) return;
        useAssistantStore.getState().applySessionActivity(payload);
      },
      onProjectDeleted() {
        if (disposed) return;
        if (sourceRef.current) {
          sourceRef.current.close();
          sourceRef.current = null;
        }
      },
    });
    sourceRef.current = source;

    return () => {
      disposed = true;
      if (sourceRef.current) {
        sourceRef.current.close();
        sourceRef.current = null;
      }
    };
  }, [
    clearWorkspaceNotifications,
    markChanges,
    onTerminal,
    invalidateEntities,
    projectName,
    refreshProject,
  ]);
}
