import { useState } from "react";
import { useAssistantStore } from "@/stores/assistant-store";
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
      state.draftTurn || state.pendingQuestion || state.pendingApprovals.length);
  });
  return candidates.find(s => s.id === state.currentSessionId) ??
    candidates.sort((a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at))[0];
}

export function useAuthoringRequest(destination: Destination) {
  const agent = useStudioAgent();
  const { openSession, location } = useStudio();
  const episode = destination.mode === "new" ? undefined : destination.episodeId;
  const story = destination.mode === "story";
  const waitingForDraft = useAssistantStore(state =>
    story && !idleSession(state, location.project, destination.episodeId, true),
  );
  const [sending, setSending] = useState<{ episode?: number }>();
  const pending = waitingForDraft || (!!sending && sending.episode === episode);

  async function send(content: string, title?: string) {
    if (pending) return;
    const request = { episode };
    setSending(request);
    try {
      let session = episode === undefined ? undefined : idleSession(useAssistantStore.getState(), location.project, episode, story);
      if (story && !session) return;
      if (session && episode !== undefined && session.id !== useAssistantStore.getState().currentSessionId) {
        await agent.switchSession(session.id);
        if (useAssistantStore.getState().currentSessionId !== session.id) return;
        if (idleSession(useAssistantStore.getState(), location.project, episode, false)?.id !== session.id) session = undefined;
      }
      if (!session) agent.createNewSession();
      openSession(session?.id ?? NEW_SESSION);
      if (await agent.sendMessage(content, undefined, undefined, episode, title)) {
        requestAnimationFrame(() => document.querySelector<HTMLTextAreaElement>("[data-agent-composer]")?.focus());
      }
    } finally {
      setSending(current => current === request ? undefined : current);
    }
  }

  return { send: (content: string, title?: string) => void send(content, title), pending };
}
