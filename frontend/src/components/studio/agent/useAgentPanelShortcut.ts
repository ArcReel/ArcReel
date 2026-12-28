import { useEffect } from "react";
import { useAssistantStore } from "@/stores/assistant-store";
import { NEW_SESSION } from "./useStudioSessionRoute";

function isEditable(target: EventTarget | null): boolean {
  return target instanceof HTMLElement && (target.isContentEditable || target.closest("input, textarea, select") !== null);
}

export function resumeSessionId() {
  const { currentSessionId, isDraftSession, sessions } = useAssistantStore.getState();
  return isDraftSession ? NEW_SESSION : currentSessionId ?? sessions[0]?.id ?? NEW_SESSION;
}

/** 斜杠键开合 Agent 面板：打开时回到上次的会话或最新会话，正在输入时不拦截。 */
export function useAgentPanelShortcut(
  open: boolean,
  openSession: (session: string) => void,
  closeAgent: () => void,
) {
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "/" || event.defaultPrevented || event.metaKey || event.ctrlKey || event.altKey) return;
      if (isEditable(event.target)) return;
      event.preventDefault();
      if (open) {
        closeAgent();
        return;
      }
      openSession(resumeSessionId());
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [closeAgent, open, openSession]);
}
