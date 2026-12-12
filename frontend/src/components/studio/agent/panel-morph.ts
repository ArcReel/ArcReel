import { flushSync } from "react-dom";
import { isStudioGlassReduced } from "@/studio-glass";

/** 与 css/studio-glass.css 的 view-transition-name 规则对应：面板常带此标记，会话行只在形变的一端带上。 */
const MORPH_ATTRIBUTE = "data-agent-morph";

type ViewTransitionDocument = Document & {
  startViewTransition?: (update: () => void) => { finished: Promise<void> };
};

/**
 * 面板在会话行与 Agent 列之间形变：浏览器分别截取更新前后的两端（行或面板），只动 transform 与透明度。
 * 侧栏收轨、舞台变窄等布局变化随同一次提交即时完成，所以收回时落点是恢复布局后的行。
 * 减弱动态或浏览器不支持时直接切换。
 */
export function morphAgentPanel(update: () => void, edge: { from?: HTMLElement | null; to?: () => HTMLElement | null }) {
  const doc = document as ViewTransitionDocument;
  if (isStudioGlassReduced("motion") || typeof doc.startViewTransition !== "function") {
    update();
    return;
  }
  edge.from?.setAttribute(MORPH_ATTRIBUTE, "");
  let target: HTMLElement | null = null;
  const transition = doc.startViewTransition(() => {
    flushSync(update);
    edge.from?.removeAttribute(MORPH_ATTRIBUTE);
    target = edge.to?.() ?? null;
    target?.setAttribute(MORPH_ATTRIBUTE, "");
  });
  void transition.finished.finally(() => {
    edge.from?.removeAttribute(MORPH_ATTRIBUTE);
    target?.removeAttribute(MORPH_ATTRIBUTE);
  });
}
