import type { AttachedImage } from "@/hooks/useImageAttachments";
import { useAssistantStore } from "@/stores/assistant-store";
import { useStudio, useStudioAgent } from "../studio-context";
import { NEW_SESSION } from "./useStudioSessionRoute";

export function useAuthoringRequest() {
  const agent = useStudioAgent();
  const { openSession } = useStudio();
  const pending = useAssistantStore(s => s.sending || s.messagesLoading);

  function send(content: string, images?: AttachedImage[]) {
    const state = useAssistantStore.getState();
    if (state.sending || state.messagesLoading) return;
    const session = state.sessionConfig?.archived_readonly ? null : state.currentSessionId;
    if (!session && !state.isDraftSession) agent.createNewSession();
    openSession(session ?? NEW_SESSION);
    void agent.sendMessage(content, images).then(accepted => {
      if (!accepted) return;
      requestAnimationFrame(() => document.querySelector<HTMLTextAreaElement>("[data-agent-composer]")?.focus());
    });
  }

  return { send, pending };
}
