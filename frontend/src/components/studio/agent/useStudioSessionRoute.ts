import { useEffect, useRef } from "react";
import type { AssistantSessionApi } from "@/hooks/useAssistantSession";
import { composerDraftKey, useAssistantStore } from "@/stores/assistant-store";
import type { StudioLocation } from "../studio-location";

/** 地址里的新会话草稿哨兵。 */
export const NEW_SESSION = "new";

/**
 * 地址是打开哪个会话的唯一来源：地址变了就切会话；会话在面板内被动作换掉（草稿首条消息拿到 ID、分支、删除）时，
 * 以替换历史的方式把地址改成新会话，后退不会回到中间状态。面板关闭（session 为空）时保留已加载的会话，再次打开不重载。
 */
export function useStudioSessionRoute(
  location: StudioLocation,
  go: (next: StudioLocation, options?: { replace?: boolean }) => void,
  agent: AssistantSessionApi,
) {
  const currentSessionId = useAssistantStore((s) => s.currentSessionId);
  const seen = useRef<{ route: string | null; current: string | null } | null>(null);

  useEffect(() => {
    const previous = seen.current;
    seen.current = { route: location.session, current: currentSessionId };
    const routeChanged = previous === null || previous.route !== location.session;
    const store = useAssistantStore.getState();
    if (routeChanged) {
      if (location.session === null && previous?.route) {
        store.cancelAuthoring(composerDraftKey(location.project, previous.route === NEW_SESSION ? null : previous.route));
      } else if (location.session === NEW_SESSION) {
        if (store.currentSessionId !== null || !store.isDraftSession) agent.createNewSession();
      } else if (location.session !== null && !(store.messagesLoading && store.currentSessionId === location.session)) {
        void agent.switchSession(location.session);
      }
      return;
    }
    // 地址已指向加载完成的会话（深链冷开）时保留 approval 等参数。
    if (previous.current === currentSessionId || location.session === null || location.session === currentSessionId) return;
    if (currentSessionId !== null) {
      go({ ...location, session: currentSessionId, approvalId: null }, { replace: true });
    } else if (!store.isDraftSession && location.session !== NEW_SESSION) {
      go({ ...location, session: null, approvalId: null }, { replace: true });
    }
  }, [agent, currentSessionId, go, location]);
}
