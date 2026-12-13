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
    default: return `${target.kind}:${target.episode_id}`;
  }
}

// 命中测试同时考虑滚动裁切、网格背后的 inert 胶片条和覆盖式抽屉。
function visible(node: HTMLElement) {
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
    const detail = find(`aside[data-asset="${asset}"]`);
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
  const frame = useRef(0);
  const current = useRef(location);
  const scripts = useProjectsStore((s) => s.currentScripts);
  const project = useProjectsStore((s) => s.currentProjectData);
  const view = useStudioStore((s) => s.viewState);

  const paint = useCallback(() => {
    cancelAnimationFrame(frame.current);
    frame.current = requestAnimationFrame(() => {
      clearDots();
      for (const [id, change] of pending.current) {
        const { object, dot, tile } = locate(change.target, current.current, change.grid);
        if (object && visible(object)) {
          pending.current.delete(id);
          clearTimeout(pulses.current.get(object));
          object.dataset.changePulse = id;
          pulses.current.set(object, window.setTimeout(() => {
            delete object.dataset.changePulse;
            pulses.current.delete(object);
          }, 3100));
        } else {
          dot?.setAttribute("data-change-dot", "");
          tile?.setAttribute("data-change-dot", "");
        }
      }
    });
  }, []);
  useLayoutEffect(() => {
    if (current.current !== location) clearPulses(pulses.current);
    current.current = location;
    if (pending.current.size) paint();
  }, [location, scripts, project, view, paint]);
  useLayoutEffect(() => {
    const timers = pulses.current;
    const changes = pending.current;
    return () => {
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
