import { flushSync } from "react-dom";
import { isStudioGlassReduced } from "@/studio-glass";

/** 只捕获面板本身。侧栏随布局即时更新，提交后才能确定焦点要回到哪一行。 */
export function transitionAgentPanel(update: () => void, afterUpdate?: () => void) {
  const commit = () => {
    flushSync(update);
    afterUpdate?.();
  };
  if (document.documentElement.dataset.sgMotion === "reduce" || isStudioGlassReduced("motion") || !document.startViewTransition) {
    commit();
    return;
  }
  document.startViewTransition(commit);
}
