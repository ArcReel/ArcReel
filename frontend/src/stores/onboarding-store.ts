import { create } from "zustand";
import { API } from "@/api";
import type { OnboardingEvent, OnboardingProgress } from "@/types";

interface OnboardingState {
  seen: boolean | null;
  seenConfirmed: boolean;
  active: boolean;
  replay: number;
  openCount: number;
  progress: OnboardingProgress | null;
  newProjectRequested: boolean;
  loadStatus: (options?: { signal?: AbortSignal }) => Promise<void>;
  refreshProgress: (options?: { signal?: AbortSignal }) => Promise<void>;
  start: () => void;
  openChecklist: () => void;
  exit: (action?: "completed" | "skipped") => void;
  complete: () => void;
  track: (event: OnboardingEvent) => void;
  requestNewProject: () => void;
  takeNewProjectRequest: () => boolean;
}

export const useOnboardingStore = create<OnboardingState>((set, get) => {
  let progressSeq = 0;
  const persistSeen = (action: "completed" | "skipped") => {
    if (get().seenConfirmed) return;
    void API.markOnboardingSeen(action)
      .then(() => set({ seenConfirmed: true }))
      .catch((err) => {
        console.warn("[onboarding] failed to mark tour as seen", err);
      });
  };

  return {
    seen: null,
    seenConfirmed: false,
    active: false,
    replay: 0,
    openCount: 0,
    progress: null,
    newProjectRequested: false,

    loadStatus: async (options = {}) => {
      try {
        const { seen } = await API.getOnboardingStatus({ signal: options.signal });
        if (options.signal?.aborted) return;
        if (get().seen === true) return;
        set({ seen, seenConfirmed: seen });
      } catch (err) {
        if (options.signal?.aborted) return;
        console.warn("[onboarding] status fetch failed; suppressing auto-start", err);
        set({ seen: true });
      }
    },

    refreshProgress: async (options = {}) => {
      const seq = ++progressSeq;
      try {
        const progress = await API.getOnboardingProgress({ signal: options.signal });
        if (!options.signal?.aborted && seq === progressSeq) set({ progress });
      } catch (err) {
        if (!options.signal?.aborted) console.warn("[onboarding] progress fetch failed", err);
      }
    },

    start: () => set((state) => ({ active: true, replay: state.replay + 1 })),

    openChecklist: () => set((state) => ({ openCount: state.openCount + 1 })),

    exit: (action = "skipped") => {
      set({ active: false, seen: true });
      persistSeen(action);
    },

    complete: () => {
      set({ active: true, seen: true });
      persistSeen("completed");
    },

    track: (event) => {
      void API.recordOnboardingEvent(event).catch((err) => {
        console.warn("[onboarding] failed to record event", err);
      });
    },

    requestNewProject: () => set({ newProjectRequested: true }),

    takeNewProjectRequest: () => {
      if (!get().newProjectRequested) return false;
      set({ newProjectRequested: false });
      return true;
    },
  };
});
