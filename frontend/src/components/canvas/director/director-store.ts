import type { DirectorScene } from "@/types/director";
import { pruneMotion } from "./motion/tracks";

interface History {
  past: DirectorScene[];
  scene: DirectorScene;
  future: DirectorScene[];
}

type Action = { type: "edit"; scene: DirectorScene } | { type: "undo" | "redo" };

export function createHistory(scene: DirectorScene): History {
  return { past: [], scene, future: [] };
}

export function editHistory(state: History, action: Action): History {
  const { past, scene, future } = state;
  switch (action.type) {
    case "edit": {
      const next = pruneMotion(action.scene);
      if (JSON.stringify(next) === JSON.stringify(scene)) return state;
      return { past: [...past.slice(-49), scene], scene: next, future: [] };
    }
    case "undo":
      return past.length ? { past: past.slice(0, -1), scene: past[past.length - 1], future: [scene, ...future] } : state;
    case "redo":
      return future.length ? { past: [...past, scene], scene: future[0], future: future.slice(1) } : state;
  }
}
