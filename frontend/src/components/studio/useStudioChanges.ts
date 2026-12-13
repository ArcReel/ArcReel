import { useCallback, useLayoutEffect, useRef } from "react";
import { useProjectsStore } from "@/stores/projects-store";
import type { FocusTarget, ProjectChange } from "@/types";
import type { StudioLocation } from "./studio-location";
import { useStudioStore } from "./studio-store";

type Change = Pick<ProjectChange, "target" | "entity_type" | "action">;

function changeKey(target: FocusTarget) {
  switch (target.kind) {
    case "shot": return `shot:${target.episode_id}:${target.shot_id}`;
    case "asset": return `asset:${target.asset_type}/${target.asset_id}`;
    case "session": case "approval": return `session:${target.session_id}`;
    // 同一集的多条剪法各自提示，片段改动归到所属时间线。
    case "timeline": case "clip": return `timeline:${target.episode_id}:${target.timeline_id}`;
    default: return `${target.kind}:${target.episode_id}`;
  }
}

// 命中测试同时考虑滚动裁切、网格背后的 inert 胶片条和覆盖式抽屉。
function visible(node: Element) {
  if (node.closest("[inert]")) return false;
  const rect = node.getBoundingClientRect();
  return rect.width > 0 && rect.height > 0 &&
    node.contains(document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2));
}

function locate(target: FocusTarget, location: StudioLocation, grid: boolean) {
  const find = (selector: string) => document.querySelector<HTMLElement>(selector);
  if ("session_id" in target) return { object: find(`[data-session-id="${CSS.escape(target.session_id)}"]`) };
  const episode = "episode_id" in target ? find(`[data-episode="${target.episode_id}"]`) : null;
  if ("episode_id" in target && target.episode_id !== location.episode) return { dot: episode };
  const stage = target.kind === "asset" ? "assets" : target.kind === "shot" || grid ? "shots"
    : target.kind === "episode" ? "script" : "edit";
  const dot = find(`[data-stage="${stage}"]`) ?? episode;
  if ((target.kind === "timeline" || target.kind === "clip") && location.stage === "edit") {
    // 别的剪法被改时只在时间线选择器上留点，不打亮正在编辑的这条。
    const selection = location.selection;
    const open = selection?.kind === "timeline" || selection?.kind === "clip" ? selection.timeline_id : null;
    if (open !== target.timeline_id) return { dot: find('[data-testid="edit-timeline-picker"]') ?? dot };
  }
  if (target.kind === "shot") {
    const id = CSS.escape(target.shot_id);
    const preview = find(`[data-viewer-shot="${id}"]`) ?? find(`[data-preview-shot="${id}"]`);
    if (preview && visible(preview)) return { object: preview };
    const tiles = Array.from(document.querySelectorAll<HTMLElement>(`[data-shot-id="${id}"]`));
    const tile = tiles.find((node) => !node.closest("[inert]"));
    return { object: tile, tile: location.stage === "shots" ? tile : null, dot };
  }
  if (target.kind === "asset") {
    const asset = CSS.escape(`${target.asset_type}/${target.asset_id}`);
    const detail = find(`li[data-asset="${asset}"]`) ?? find(`aside[data-asset="${asset}"]`);
    const owner = CSS.escape(`${target.asset_type}/${target.asset_id.split("/")[0]}`);
    const card = find(`button[data-asset="${owner}"]`);
    return { object: detail ?? card, dot };
  }
  return { object: location.stage === stage && location.view === "workbench" ? find("[data-stage-content]") : null, dot };
}

function clearPulses(timers: Map<HTMLElement, number>) {
  for (const [node, timer] of timers) {
    clearTimeout(timer);
    delete node.dataset.changePulse;
  }
  timers.clear();
}

function clearDots() {
  document.querySelectorAll("[data-change-dot]").forEach((node) => node.removeAttribute("data-change-dot"));
}

export function useStudioChanges(location: StudioLocation) {
  const pending = useRef(new Map<string, { target: FocusTarget; grid: boolean }>());
  const pulses = useRef(new Map<HTMLElement, number>());
  const observer = useRef<IntersectionObserver | null>(null);
  const frame = useRef(0);
  const current = useRef(location);
  const scripts = useProjectsStore((s) => s.currentScripts);
  const project = useProjectsStore((s) => s.currentProjectData);
  const view = useStudioStore((s) => s.viewState);
  const drawerOpen = useStudioStore((s) => s.inspectorDrawerOpen);

  const paint = useCallback(() => {
    observer.current?.disconnect();
    observer.current = null;
    cancelAnimationFrame(frame.current);
    frame.current = requestAnimationFrame(() => {
      clearDots();
      const pulse = (id: string, object: HTMLElement) => {
        pending.current.delete(id);
        clearTimeout(pulses.current.get(object));
        object.dataset.changePulse = id;
        pulses.current.set(object, window.setTimeout(() => {
          delete object.dataset.changePulse;
          pulses.current.delete(object);
        }, 3100));
      };
      const waiting = new Map<Element, Array<() => void>>();
      const dotCounts = new Map<HTMLElement, number>();
      for (const [id, change] of pending.current) {
        const { object, dot, tile } = locate(change.target, current.current, change.grid);
        if (object && visible(object)) {
          pulse(id, object);
          continue;
        }
        if (dot) {
          dot.setAttribute("data-change-dot", "");
          dotCounts.set(dot, (dotCounts.get(dot) ?? 0) + 1);
        }
        tile?.setAttribute("data-change-dot", "");
        if (!object) continue;
        const callbacks = waiting.get(object) ?? [];
        callbacks.push(() => {
          pulse(id, object);
          tile?.removeAttribute("data-change-dot");
          if (!dot) return;
          const left = (dotCounts.get(dot) ?? 1) - 1;
          dotCounts.set(dot, left);
          if (!left) dot.removeAttribute("data-change-dot");
        });
        waiting.set(object, callbacks);
      }
      // 滚动时只复核跨过阈值的待提示节点。相交的卡片仍可能被抽屉遮挡。
      if (!waiting.size || typeof IntersectionObserver === "undefined") return;
      const watch = new IntersectionObserver((entries) => {
        if (observer.current !== watch) return;
        for (const { target: node, isIntersecting } of entries) {
          const callbacks = waiting.get(node);
          if (!callbacks || !isIntersecting || !visible(node)) continue;
          watch.unobserve(node);
          waiting.delete(node);
          callbacks.forEach((run) => run());
        }
        if (!waiting.size) observer.current = null;
      }, { threshold: [0.5, 1] });
      observer.current = watch;
      for (const node of waiting.keys()) watch.observe(node);
    });
  }, []);
  useLayoutEffect(() => {
    if (current.current !== location) clearPulses(pulses.current);
    current.current = location;
    if (pending.current.size) paint();
  }, [location, scripts, project, view, drawerOpen, paint]);
  useLayoutEffect(() => {
    // Agent 抽屉通过 View Transition 收回，截图层结束时不会触发元素的 transitionend。
    const transition = document.activeViewTransition;
    if (!transition) return;
    let disposed = false;
    void transition.finished.then(() => {
      if (!disposed && pending.current.size) paint();
    }, () => {});
    return () => { disposed = true; };
  }, [location, paint]);
  useLayoutEffect(() => {
    const timers = pulses.current;
    const changes = pending.current;
    return () => {
      observer.current?.disconnect();
      observer.current = null;
      cancelAnimationFrame(frame.current);
      changes.clear();
      clearPulses(timers);
      clearDots();
    };
  }, [location.project]);

  return useCallback((changes: Change[]) => {
    for (const change of changes) {
      if (!change.target) continue;
      const id = changeKey(change.target);
      if (change.action === "deleted") pending.current.delete(id);
      else pending.current.set(id, { target: change.target, grid: change.entity_type === "grid" });
    }
    paint();
  }, [paint]);
}
