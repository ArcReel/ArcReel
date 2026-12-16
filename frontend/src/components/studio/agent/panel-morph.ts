import { flushSync } from "react-dom";
import { isStudioGlassReduced } from "@/studio-glass";
import { NEW_SESSION } from "./useStudioSessionRoute";

type Direction = "open" | "close";
type Rect = { x: number; y: number; width: number; height: number; radius: number };
type Columns = { side: number; agent: number };
type Frame = Columns & {
  rect: Rect;
  content: number;
  lift: number;
  orb: number;
  orbScale: number;
  contentScale: number;
};

let active: { direction: Direction; current: Frame; cancel: () => void } | undefined;
let landing: Animation | undefined;

export function cancelAgentMorph() {
  active?.cancel();
  landing?.cancel();
  landing = undefined;
}

export function reducedAgentMotion() {
  return document.documentElement.dataset.sgMotion === "reduce" || isStudioGlassReduced("motion");
}

const clamp = (n: number) => Math.max(0, Math.min(1, n));
const mix = (a: number, b: number, u: number) => a + (b - a) * u;
function smooth(u: number, start: number, end: number) {
  const t = clamp((u - start) / (end - start));
  return t * t * (3 - 2 * t);
}

// 单位质量，临界阻尼 c = 2√k。给定初速度，按有限时长归一化，终点无需补帧。
function spring(stiffness: number, duration: number) {
  const w = Math.sqrt(stiffness);
  const response = (t: number) => 1 - (1 + (w - 2) * t) * Math.exp(-w * t);
  const end = response(duration / 1000);
  return (ms: number) => response(Math.min(duration, Math.max(0, ms)) / 1000) / end;
}
const expand = spring(380, 340);
const tuck = spring(500, 250);

function resolveSessionAnchor(sidebar: HTMLElement, id: string) {
  const create = sidebar.querySelector<HTMLElement>("#studio-session-new");
  const anchor = id === NEW_SESSION ? create :
    sidebar.querySelector<HTMLElement>(`[data-session-id="${CSS.escape(id)}"]`) ??
    sidebar.querySelector<HTMLElement>('[aria-controls="studio-session-list"]') ?? create;
  anchor?.scrollIntoView({ block: "nearest", behavior: "instant" });
  return anchor;
}

function measure(node: HTMLElement): Rect {
  const { x, y, width, height } = node.getBoundingClientRect();
  // 按下时按钮还有轻微缩放，用布局尺寸识别圆形入口，半径取实际可见尺寸。
  const radius = node.offsetWidth === 36 && node.offsetHeight === 36
    ? Math.min(width, height) / 2 : parseFloat(getComputedStyle(node).borderRadius) || 12;
  return { x, y, width, height, radius };
}

function interpolate(a: Rect, b: Rect, u: number): Rect {
  return {
    x: mix(a.x, b.x, u), y: mix(a.y, b.y, u),
    width: mix(a.width, b.width, u), height: mix(a.height, b.height, u),
    radius: mix(a.radius, b.radius, u),
  };
}

function frameAt(start: Frame, finish: Columns & { rect: Rect }, opening: boolean, u: number): Frame {
  const reveal = opening ? smooth(u, .14, .76) : smooth(u, 0, .36);
  const bloom = opening ? smooth(u, 0, .34) : smooth(u, .34, .88);
  const land = opening ? smooth(u, .58, 1) : smooth(u, .88, 1);
  return {
    rect: interpolate(start.rect, finish.rect, u),
    side: mix(start.side, finish.side, u), agent: mix(start.agent, finish.agent, u),
    content: mix(start.content, opening ? 1 : 0, reveal),
    lift: mix(start.lift, 1, opening ? bloom : reveal) * (1 - land),
    orb: mix(start.orb, opening ? 0 : .9, bloom) * (1 - land),
    orbScale: mix(start.orbScale, opening ? 1.32 : .94, bloom),
    contentScale: mix(start.contentScale, opening ? 1 : .93, reveal),
  };
}

// cloneNode 不保留滚动位置。卸载前只读，挂入文档、有真实尺寸后再一次性写回。
function freeze(panel: HTMLElement) {
  const copy = panel.cloneNode(true) as HTMLElement;
  copy.inert = true;
  copy.setAttribute("aria-hidden", "true");
  copy.removeAttribute("id");
  copy.removeAttribute("data-testid");
  copy.removeAttribute("data-studio-drawer");
  copy.removeAttribute("data-overlay");
  const children = copy.querySelectorAll("*");
  const offsets: [Element, number, number][] = [];
  panel.querySelectorAll("*").forEach((node, i) => {
    const child = children[i];
    child.removeAttribute("id");
    child.removeAttribute("data-testid");
    if (node.scrollTop || node.scrollLeft) offsets.push([child, node.scrollTop, node.scrollLeft]);
  });
  return {
    copy,
    mount() {
      document.body.append(copy);
      for (const [node, top, left] of offsets) {
        node.scrollTop = top;
        node.scrollLeft = left;
      }
    },
  };
}

function pulse(anchor: HTMLElement) {
  if (!anchor.isConnected || reducedAgentMotion()) return;
  landing = anchor.animate?.([
    { transform: "scale(.975)", boxShadow: "0 0 0 3px var(--sg-brand-soft-2)" },
    { transform: "none", boxShadow: "0 0 0 6px transparent" },
  ], { duration: 280, easing: getComputedStyle(anchor).getPropertyValue("--sg-ease-out") });
}

/** 先提交目标布局，再在同一帧还原起点。反向操作继承画面上的几何和材质进度。 */
export function transitionAgentPanel(direction: Direction, session: string, update: () => void) {
  const previous = active?.direction !== direction ? active?.current : undefined;
  cancelAgentMorph();
  const opening = direction === "open";
  const shell = document.querySelector<HTMLElement>('[data-testid="studio-shell"]');
  const sidebar = shell?.querySelector<HTMLElement>('[data-testid="studio-sidebar"]');
  const findPanel = () => shell?.querySelector<HTMLElement>('[data-testid="studio-agent"]');
  if (!shell || !sidebar || reducedAgentMotion()) {
    flushSync(update);
    if (opening) findPanel()?.animate?.([{ opacity: 0 }, { opacity: 1 }], { duration: 120 });
    else if (sidebar) resolveSessionAnchor(sidebar, session)?.focus({ preventScroll: true });
    return;
  }

  const gap = parseFloat(shell.style.getPropertyValue("--studio-gap"));
  const columns = (panel?: Rect): Columns => ({
    side: sidebar.getBoundingClientRect().width,
    agent: panel && shell.dataset.agent !== "drawer" ? panel.width + gap : 0,
  });
  const source = opening ? resolveSessionAnchor(sidebar, session) : findPanel();
  const before = source && measure(source);
  const start = previous ?? (before && {
    ...columns(opening ? undefined : before), rect: before,
    content: opening ? 0 : 1, lift: opening ? 1 : 0, orb: opening ? .92 : 0,
    orbScale: opening ? 1 : 1.25, contentScale: opening ? .94 : 1,
  });
  const frozen = !opening && source && before?.width ? freeze(source) : null;

  flushSync(update);
  const target = opening ? findPanel() : resolveSessionAnchor(sidebar, session);
  if (!opening) target?.focus({ preventScroll: true });
  if (!target || !start || !before?.width) return;
  const end = measure(target);
  if (!end.width) return;
  const full = opening ? end : before;
  const small = opening ? start.rect : end;
  const fy = clamp((small.y - full.y) / Math.max(1, full.height - small.height));
  const finish = { ...columns(opening ? full : undefined), rect: end };
  const glide = start.side !== finish.side || start.agent !== finish.agent;
  const finalColumns = shell.style.getPropertyValue("--studio-cols");
  const panel = frozen?.copy ?? target;
  const content = panel.firstElementChild;
  const echo = shell.querySelector("[data-agent-echo] > *");
  if (!(content instanceof HTMLElement) || !echo) return;
  const lens = document.createElement("div");
  lens.className = "sg-agent-morph-lens";
  lens.dataset.agentMorphLens = "";
  lens.setAttribute("aria-hidden", "true");
  const frost = document.createElement("div");
  frost.className = "sg-agent-morph-frost";
  const orb = echo.cloneNode(true) as HTMLElement;
  lens.append(frost, orb);
  const melt = document.documentElement.dataset.sgTransparency !== "reduce";
  const original = panel.style.cssText;
  Object.assign(panel.style, {
    position: "fixed", left: `${full.x}px`, top: `${full.y}px`, width: `${full.width}px`, height: `${full.height}px`,
    zIndex: "60", margin: "0", pointerEvents: "none",
  });
  frozen?.mount();
  document.body.append(lens);
  if (glide) shell.dataset.agentMorphing = "true";

  let appliedColumns = finalColumns;
  let raf = 0;
  const cancel = () => {
    cancelAnimationFrame(raf);
    window.removeEventListener("resize", cancel);
    lens.remove();
    if (frozen) panel.remove();
    else {
      panel.style.cssText = original;
      content.removeAttribute("style");
    }
    if (glide) {
      delete shell.dataset.agentMorphing;
      // 后退或布局偏好变化时 React 可能已经写入新的列宽。
      if (shell.style.getPropertyValue("--studio-cols") === appliedColumns) {
        shell.style.setProperty("--studio-cols", finalColumns);
      }
    }
    active = undefined;
  };
  const flight = { direction, current: start, cancel };
  active = flight;

  const paint = (u: number) => {
    const state = frameAt(start, finish, opening, u);
    flight.current = state;
    const { x, y, width, height, radius } = state.rect;
    // 固定排版尺寸，裁切窗口横向居中，纵向跟随会话在面板中的相对位置。
    const left = Math.max(0, full.width - width) / 2;
    const dy = Math.max(0, full.height - height);
    const top = dy * fy;
    panel.style.clipPath = `inset(${top}px ${left}px ${dy - top}px ${left}px round ${radius}px)`;
    panel.style.transform = `translate3d(${x - left - full.x}px,${y - top - full.y}px,0)`;
    panel.style.opacity = String(state.content);
    content.style.transform = `scale(${state.contentScale})`;
    if (melt) content.style.filter = state.content === 1 ? "none" : `blur(${1.5 * (1 - state.content)}px)`;

    lens.style.transform = `translate3d(${x}px,${y}px,0)`;
    lens.style.width = `${width}px`;
    lens.style.height = `${height}px`;
    lens.style.borderRadius = `${radius}px`;
    lens.style.opacity = String(state.lift);
    frost.style.opacity = String(1 - state.content);
    orb.style.opacity = String(state.orb);
    orb.style.transform = `scale(${state.orbScale})`;
    if (glide) {
      // 零列间距时把侧栏右侧的间距放进第一列；第二列已含面板右侧的间距。
      appliedColumns = `${(state.side + gap).toFixed(2)}px ${state.agent.toFixed(2)}px minmax(0,1fr)`;
      shell.style.setProperty("--studio-cols", appliedColumns);
    }
  };

  window.addEventListener("resize", cancel);
  paint(0);
  const progress = opening ? expand : tuck;
  const begin = performance.now();
  const tick = (now: number) => {
    const u = progress(now - begin);
    paint(u);
    if (u < 1) {
      raf = requestAnimationFrame(tick);
    } else {
      cancel();
      if (!opening) pulse(target);
    }
  };
  raf = requestAnimationFrame(tick);
}
