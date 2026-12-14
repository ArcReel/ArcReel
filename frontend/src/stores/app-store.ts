import { create } from "zustand";
import { useAuthStore } from "./auth-store";
import { safeLocalStorageGet, safeLocalStorageSet } from "@/utils/storage";
import type {
  FocusTarget,
  PlaybackStartRequest,
  WorkspaceFocusTarget,
  WorkspaceFocusTargetInput,
  WorkspaceNotification,
  WorkspaceNotificationInput,
} from "@/types";

type AssistantFocus = Extract<FocusTarget, { kind: "session" | "approval" }>;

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

export type PromptAuthoringScope = "current" | "pending" | "custom";

export interface PromptAuthoringOpenRequest {
  projectName: string;
  episode: number;
  scope: PromptAuthoringScope;
  currentEntryId?: string | null;
}

const PLAYBACK_START_TTL_MS = 8000;
const ALL_ENTITIES_REVISION_KEY = "__all__";

export const ASSISTANT_PANEL_DEFAULT_WIDTH = 420;
export const ASSISTANT_PANEL_MIN_WIDTH = 320;
export const ASSISTANT_PANEL_MAX_WIDTH = 640;
const ASSISTANT_PANEL_WIDTH_STORAGE_KEY = "arcreel_assistant_panel_width";
const ASSISTANT_PANEL_OPEN_STORAGE_KEY = "arcreel_assistant_panel_open";

export function clampAssistantPanelWidth(value: number): number {
  if (!Number.isFinite(value)) return ASSISTANT_PANEL_DEFAULT_WIDTH;
  return Math.min(
    ASSISTANT_PANEL_MAX_WIDTH,
    Math.max(ASSISTANT_PANEL_MIN_WIDTH, Math.round(value)),
  );
}

function readPersistedAssistantPanelWidth(): number {
  const raw = safeLocalStorageGet(ASSISTANT_PANEL_WIDTH_STORAGE_KEY);
  if (!raw) return ASSISTANT_PANEL_DEFAULT_WIDTH;
  const parsed = parseInt(raw, 10);
  if (Number.isNaN(parsed)) return ASSISTANT_PANEL_DEFAULT_WIDTH;
  return clampAssistantPanelWidth(parsed);
}

function readPersistedAssistantPanelOpen(): boolean | null {
  const raw = safeLocalStorageGet(ASSISTANT_PANEL_OPEN_STORAGE_KEY);
  return raw === "true" ? true : raw === "false" ? false : null;
}

function persistAssistantPanelOpen(open: boolean): void {
  safeLocalStorageSet(ASSISTANT_PANEL_OPEN_STORAGE_KEY, String(open));
}

interface AppState {
  scrollTarget: WorkspaceFocusTarget | null;
  triggerScrollTo: (target: WorkspaceFocusTargetInput) => void;
  clearScrollTarget: (requestId?: string) => void;
  playbackStart: PlaybackStartRequest | null;
  requestPlaybackStart: (input: Omit<PlaybackStartRequest, "request_id">) => void;
  clearPlaybackStart: (requestId?: string) => void;
  assistantToolActivitySuppressed: boolean;
  setAssistantToolActivitySuppressed: (suppressed: boolean) => void;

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

  assistantFocus: AssistantFocus | null;
  requestAssistantFocus: (target: AssistantFocus) => void;
  assistantPanelOpen: boolean;
  toggleAssistantPanel: () => void;
  setAssistantPanelOpen: (open: boolean) => void;
  assistantPanelWidth: number;
  setAssistantPanelWidth: (width: number) => void;
  persistAssistantPanelWidth: () => void;
  usagePanelOpen: boolean;
  setUsagePanelOpen: (open: boolean) => void;

  promptAuthoringRequest: PromptAuthoringOpenRequest | null;
  openPromptAuthoring: (request: PromptAuthoringOpenRequest) => void;
  closePromptAuthoring: () => void;

  capabilitiesRevision: number;
  invalidateCapabilities: () => void;

  gridsRevision: number;
  invalidateGrids: () => void;

  trashRevision: number;
  invalidateTrash: () => void;

  referenceVideoUnitsRevision: number;
  invalidateReferenceVideoUnits: () => void;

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
  scrollTarget: null,
  triggerScrollTo: (target) =>
    set({
      scrollTarget: {
        request_id: target.request_id ?? `${Date.now()}-${Math.random()}`,
        type: target.type,
        id: target.id,
        route: target.route ?? "",
        highlight: true,
        highlight_style: target.highlight_style ?? "flash",
        expires_at: target.expires_at ?? Date.now() + 3000,
        ...(target.project === undefined ? {} : { project: target.project }),
      },
    }),
  clearScrollTarget: (requestId) =>
    set((s) => {
      if (!requestId || s.scrollTarget?.request_id === requestId) {
        return { scrollTarget: null };
      }
      return s;
    }),
  playbackStart: null,
  requestPlaybackStart: (input) => {
    const requestId = `${Date.now()}-${Math.random()}`;
    set({ playbackStart: { ...input, request_id: requestId } });
    setTimeout(() => get().clearPlaybackStart(requestId), PLAYBACK_START_TTL_MS);
  },
  clearPlaybackStart: (requestId) =>
    set((s) => {
      if (!requestId || s.playbackStart?.request_id === requestId) {
        return { playbackStart: null };
      }
      return s;
    }),
  assistantToolActivitySuppressed: false,
  setAssistantToolActivitySuppressed: (suppressed) =>
    set({ assistantToolActivitySuppressed: suppressed }),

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

  assistantFocus: null,
  requestAssistantFocus: (target) => set({ assistantFocus: { ...target }, assistantPanelOpen: true }),
  assistantPanelOpen: readPersistedAssistantPanelOpen() ?? true,
  toggleAssistantPanel: () =>
    set((s) => {
      const open = !s.assistantPanelOpen;
      persistAssistantPanelOpen(open);
      return { assistantPanelOpen: open };
    }),
  setAssistantPanelOpen: (open) => set({ assistantPanelOpen: open }),
  assistantPanelWidth: readPersistedAssistantPanelWidth(),
  setAssistantPanelWidth: (width) =>
    set({ assistantPanelWidth: clampAssistantPanelWidth(width) }),
  persistAssistantPanelWidth: () => {
    const width = clampAssistantPanelWidth(get().assistantPanelWidth);
    safeLocalStorageSet(ASSISTANT_PANEL_WIDTH_STORAGE_KEY, String(width));
  },
  usagePanelOpen: false,
  setUsagePanelOpen: (open) => set({ usagePanelOpen: open }),

  promptAuthoringRequest: null,
  openPromptAuthoring: (request) => set({ promptAuthoringRequest: request }),
  closePromptAuthoring: () => set({ promptAuthoringRequest: null }),

  capabilitiesRevision: 0,
  invalidateCapabilities: () => set((s) => ({ capabilitiesRevision: s.capabilitiesRevision + 1 })),

  gridsRevision: 0,
  invalidateGrids: () => set((s) => ({ gridsRevision: s.gridsRevision + 1 })),


  trashRevision: 0,
  invalidateTrash: () => set((s) => ({ trashRevision: s.trashRevision + 1 })),

  referenceVideoUnitsRevision: 0,
  invalidateReferenceVideoUnits: () =>
    set((s) => ({ referenceVideoUnitsRevision: s.referenceVideoUnitsRevision + 1 })),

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
