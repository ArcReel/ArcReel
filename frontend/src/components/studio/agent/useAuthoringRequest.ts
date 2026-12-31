import { useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useAppStore } from "@/stores/app-store";
import { composerDraftKey, useAssistantStore } from "@/stores/assistant-store";
import { useStudio, useStudioAgent } from "../studio-context";
import { NEW_SESSION } from "./useStudioSessionRoute";

type Destination = { mode: "new" } | { mode: "episode" | "story"; episodeId: number };

function idleSession(state: ReturnType<typeof useAssistantStore.getState>, project: string, episode: number, story: boolean) {
  const candidates = state.sessions.filter(session => {
    if (story && session.id !== state.currentSessionId) return false;
    if (session.episode_id !== episode && !(story && session.episode_id == null)) return false;
    if (session.project_name !== project || session.archived_readonly ||
      session.status === "running" || session.attention || (session.activity && session.activity !== "idle")) return false;
    return session.id !== state.currentSessionId || !(state.sending || state.messagesLoading ||
      state.sessionConfig?.archived_readonly || state.sessionStatus === "running" ||
      state.draftTurn || state.pendingQuestion || state.answeringQuestion || state.pendingApprovals.length || state.respondingApprovalId);
  });
  return candidates.find(s => s.id === state.currentSessionId) ??
    candidates.sort((a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at))[0];
}

export function useAuthoringRequest(destination: Destination) {
  const { t } = useTranslation("dashboard");
  const agent = useStudioAgent();
  const { openSession, location } = useStudio();
  const episode = destination.mode === "new" ? undefined : destination.episodeId;
  const story = destination.mode === "story";
  const waitingForDraft = useAssistantStore(state =>
    story && !idleSession(state, location.project, destination.episodeId, true),
  );
  const [preparing, setPreparing] = useState(false);
  const pending = waitingForDraft || preparing;
  const switching = useRef<string | null>(null);
  const panelOpen = location.session !== null;
  useLayoutEffect(() => () => { switching.current = null; }, [location.project, episode, panelOpen]);

  async function prefill(prompt: string, title: string) {
    if (pending) return;
    const state = useAssistantStore.getState();
    const session = episode === undefined ? undefined : idleSession(state, location.project, episode, story);
    if (story && !session) return;
    if (session && episode !== undefined && (session.id !== state.currentSessionId || state.error)) {
      switching.current = session.id;
      setPreparing(true);
      try {
        const loaded = await agent.switchSession(session.id);
        const current = useAssistantStore.getState();
        if (!loaded || switching.current !== session.id || current.currentSessionId !== session.id ||
          idleSession(current, location.project, episode, story)?.id !== session.id) return;
      } finally {
        switching.current = null;
        setPreparing(false);
      }
    }
    if (!session) {
      if (!state.currentSessionId && state.sending) return;
      if (state.currentSessionId || !state.isDraftSession) agent.createNewSession();
    }
    const key = composerDraftKey(location.project, session?.id ?? null);
    openSession(session?.id ?? NEW_SESSION);
    if (!state.prefillAuthoring(key, { prompt, episodeId: episode, title })) {
      useAppStore.getState().pushToast(t("authoring_draft_conflict"), "warning");
    }
  }

  return { prefill: (prompt: string, title: string) => void prefill(prompt, title), pending };
}
