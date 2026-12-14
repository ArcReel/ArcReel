const SETTLE_MS = 1000;
const USER_SCROLL_EVENTS = ["wheel", "touchstart", "pointerdown", "keydown"] as const;

function scrollParentOf(el: HTMLElement): HTMLElement | null {
  for (let node = el.parentElement; node; node = node.parentElement) {
    const { overflowY } = getComputedStyle(node);
    if (overflowY === "auto" || overflowY === "scroll") return node;
  }
  return null;
}

/** 异步内容撑开页面时重新定位，用户开始操作后立即停止。 */
export function scrollIntoViewUntilSettled(
  el: HTMLElement,
  options: ScrollIntoViewOptions = { behavior: "smooth", block: "center" },
  until: "timeout" | "blur" = "timeout",
): () => void {
  el.scrollIntoView(options);
  if (typeof ResizeObserver === "undefined") return () => {};
  const scrollParent = scrollParentOf(el);
  let alignedTop = scrollParent?.scrollTop;
  const observer = new ResizeObserver(() => {
    // 滚动条或辅助技术也能改变位置，不一定触发滚轮或按键事件。
    if (until === "blur" && scrollParent?.scrollTop !== alignedTop) return stop();
    el.scrollIntoView(options);
    alignedTop = scrollParent?.scrollTop;
  });
  observer.observe(el);
  if (scrollParent) {
    observer.observe(scrollParent);
    for (const child of scrollParent.children) observer.observe(child);
  }
  const stop = () => {
    observer.disconnect();
    clearTimeout(timer);
    el.removeEventListener("blur", stop);
    for (const type of USER_SCROLL_EVENTS) window.removeEventListener(type, stop, true);
  };
  const timer = until === "timeout" ? setTimeout(stop, SETTLE_MS) : undefined;
  if (until === "blur") el.addEventListener("blur", stop);
  for (const type of USER_SCROLL_EVENTS) window.addEventListener(type, stop, { capture: true, passive: true });
  return stop;
}
