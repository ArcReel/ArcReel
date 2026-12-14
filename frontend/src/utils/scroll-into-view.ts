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
): () => void {
  const align = () => el.scrollIntoView(options);
  align();
  if (typeof ResizeObserver === "undefined") return () => {};
  const observer = new ResizeObserver(align);
  observer.observe(el);
  const scrollParent = scrollParentOf(el);
  if (scrollParent) {
    observer.observe(scrollParent);
    for (const child of scrollParent.children) observer.observe(child);
  }
  const stop = () => {
    observer.disconnect();
    clearTimeout(timer);
    for (const type of USER_SCROLL_EVENTS) window.removeEventListener(type, stop, true);
  };
  const timer = setTimeout(stop, SETTLE_MS);
  for (const type of USER_SCROLL_EVENTS) window.addEventListener(type, stop, { capture: true, passive: true });
  return stop;
}
