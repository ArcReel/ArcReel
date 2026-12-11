import { create } from "zustand";

import { useAssistantStore } from "@/stores/assistant-store";
import { safeLocalStorageGet, safeLocalStorageSet } from "@/utils/storage";


const DISMISSED_KEY_PREFIX = "arcreel_handoff_tip_dismissed:";

function readDismissed(projectName: string): boolean {
  return safeLocalStorageGet(DISMISSED_KEY_PREFIX + projectName) === "1";
}

interface HandoffTipState {
  pending: ReadonlySet<string>;
  seenEmpty: Readonly<Record<string, boolean>>;
  observe: (projectName: string, empty: boolean) => void;
  dismiss: (projectName: string) => void;
}

export const useHandoffTipStore = create<HandoffTipState>((set, get) => ({
  pending: new Set(),
  seenEmpty: {},
  observe: (projectName, empty) => {
    const wasEmpty = get().seenEmpty[projectName];
    if (wasEmpty === empty) return;
    set((state) => ({ seenEmpty: { ...state.seenEmpty, [projectName]: empty } }));
    if (!wasEmpty || empty || readDismissed(projectName)) return;
    set((state) => ({ pending: new Set(state.pending).add(projectName) }));
  },
  dismiss: (projectName) => {
    safeLocalStorageSet(DISMISSED_KEY_PREFIX + projectName, "1");
    if (!get().pending.has(projectName)) return;
    set((state) => {
      const pending = new Set(state.pending);
      pending.delete(projectName);
      return { pending };
    });
  },
}));

useAssistantStore.subscribe((state, prev) => {
  if (!state.sending || prev.sending || !state.currentProject) return;
  if (!readDismissed(state.currentProject)) useHandoffTipStore.getState().dismiss(state.currentProject);
});
