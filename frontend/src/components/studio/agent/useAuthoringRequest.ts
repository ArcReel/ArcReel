import { useState } from "react";
import { useAssistantStore } from "@/stores/assistant-store";
import { useStudio, useStudioAgent } from "../studio-context";
import { NEW_SESSION } from "./useStudioSessionRoute";

type Destination = { mode: "new" } | { mode: "episode"; episodeId: number };

function idleSession(project: string, episode: number) {
  const state = useAssistantStore.getState();
  const candidates = state.sessions.filter(session => {
    if (session.project_name !== project || session.episode_id !== episode || session.archived_readonly ||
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
  const episode = destination.mode === "episode" ? destination.episodeId : undefined;
  const [sending, setSending] = useState<{ episode?: number }>();
  const pending = !!sending && sending.episode === episode;

  async function send(content: string) {
    if (pending) return;
    const request = { episode };
    setSending(request);
    try {
      let session = episode === undefined ? undefined : idleSession(location.project, episode);
      if (session && episode !== undefined && session.id !== useAssistantStore.getState().currentSessionId) {
        await agent.switchSession(session.id);
        if (useAssistantStore.getState().currentSessionId !== session.id) return;
        if (idleSession(location.project, episode)?.id !== session.id) session = undefined;
      }
      if (!session) agent.createNewSession();
      openSession(session?.id ?? NEW_SESSION);
      if (await agent.sendMessage(content, undefined, undefined, episode)) {
        requestAnimationFrame(() => document.querySelector<HTMLTextAreaElement>("[data-agent-composer]")?.focus());
      }
    } finally {
      setSending(current => current === request ? undefined : current);
    }
  }

  return { send: (content: string) => void send(content), pending };
}
