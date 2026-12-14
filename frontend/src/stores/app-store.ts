import { create } from "zustand";
import { useAuthStore } from "./auth-store";
import type { WorkspaceNotification, WorkspaceNotificationInput } from "@/types";

interface ToastAction {
  label: string;
  onClick: () => void;
}

export type AppNotification = WorkspaceNotification & { action?: ToastAction; scope?: "global" };

export interface Toast {
  id: string;
  text: string;
  tone: "info" | "success" | "error" | "warning";
  action?: ToastAction;
}

const ALL_ENTITIES_REVISION_KEY = "__all__";

interface AppState {
  toast: Toast | null;
  pushToast: (text: string, tone?: Toast["tone"], options?: { action?: ToastAction }) => void;
  pushNotification: (
    text: string,
    tone?: Toast["tone"],
    options?: { target?: WorkspaceNotification["target"]; action?: ToastAction; silent?: boolean; scope?: "global" },
  ) => string;
  updateNotificationText: (id: string, text: string) => void;
  workspaceNotifications: AppNotification[];
  markAllWorkspaceNotificationsRead: () => void;
  removeWorkspaceNotification: (id: string) => void;
  clearWorkspaceNotifications: () => void;

  capabilitiesRevision: number;
  invalidateCapabilities: () => void;

  gridsRevision: number;
  invalidateGrids: () => void;

  trashRevision: number;
  invalidateTrash: () => void;

  entityRevisions: Record<string, number>;
  invalidateEntities: (keys: string[]) => void;
  invalidateAllEntities: () => void;
  getEntityRevision: (key: string) => number;
}

const MAX_WORKSPACE_NOTIFICATIONS = 40;

function buildWorkspaceNotification(
  input: WorkspaceNotificationInput,
): WorkspaceNotification {
  return {
    id: `${Date.now()}-${Math.random()}`,
    text: input.text,
    tone: input.tone ?? "info",
    created_at: Date.now(),
    read: input.read ?? false,
    target: input.target ?? null,
  };
}

export const useAppStore = create<AppState>((set, get) => ({
  toast: null,
  pushToast: (text, tone = "info", options) =>
    set({
      toast: { id: `${Date.now()}-${Math.random()}`, text, tone, action: options?.action },
    }),
  pushNotification: (text, tone = "info", options) => {
    const note = {
      ...buildWorkspaceNotification({ text, tone, target: options?.target ?? null }),
      scope: options?.target ? undefined : options?.scope,
      // 项目内目标由当前工作台重新校验。只有独立的返回入口需要随通知保留。
      action: options?.target ? undefined : options?.action,
    };
    set((s) => ({
      toast: options?.silent ? s.toast : { id: note.id, text, tone, action: options?.action },
      workspaceNotifications: [note, ...s.workspaceNotifications].slice(0, MAX_WORKSPACE_NOTIFICATIONS),
    }));
    return note.id;
  },
  updateNotificationText: (id, text) => set((s) => ({
    toast: s.toast?.id === id ? { ...s.toast, text } : s.toast,
    workspaceNotifications: s.workspaceNotifications.map((note) => note.id === id ? { ...note, text } : note),
  })),
  workspaceNotifications: [],
  markAllWorkspaceNotificationsRead: () =>
    set((s) => ({
      workspaceNotifications: s.workspaceNotifications.map((item) =>
        item.read ? item : { ...item, read: true }
      ),
    })),
  removeWorkspaceNotification: (id) =>
    set((s) => ({
      workspaceNotifications: s.workspaceNotifications.filter((item) => item.id !== id),
    })),
  clearWorkspaceNotifications: () => set((s) => ({
    workspaceNotifications: s.workspaceNotifications.filter((item) => item.scope === "global"),
  })),

  capabilitiesRevision: 0,
  invalidateCapabilities: () => set((s) => ({ capabilitiesRevision: s.capabilitiesRevision + 1 })),

  gridsRevision: 0,
  invalidateGrids: () => set((s) => ({ gridsRevision: s.gridsRevision + 1 })),


  trashRevision: 0,
  invalidateTrash: () => set((s) => ({ trashRevision: s.trashRevision + 1 })),

  entityRevisions: {},
  invalidateEntities: (keys) =>
    set((s) => {
      const normalizedKeys = [...new Set(keys.filter(Boolean))];
      if (normalizedKeys.length === 0) {
        return s;
      }

      const entityRevisions = { ...s.entityRevisions };
      for (const key of normalizedKeys) {
        entityRevisions[key] = (entityRevisions[key] ?? 0) + 1;
      }
      return { entityRevisions };
    }),
  invalidateAllEntities: () =>
    set((s) => ({
      entityRevisions: {
        ...s.entityRevisions,
        [ALL_ENTITIES_REVISION_KEY]:
          (s.entityRevisions[ALL_ENTITIES_REVISION_KEY] ?? 0) + 1,
      },
    })),
  getEntityRevision: (key) => {
    const entityRevisions = get().entityRevisions;
    return (
      (entityRevisions[key] ?? 0) +
      (entityRevisions[ALL_ENTITIES_REVISION_KEY] ?? 0)
    );
  },
}));

useAuthStore.subscribe((state, previous) => {
  if (state.sessionVersion !== previous.sessionVersion) {
    useAppStore.setState({ toast: null, workspaceNotifications: [] });
  }
});
