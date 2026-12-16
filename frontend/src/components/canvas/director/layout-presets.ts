import { MathUtils } from "three";
import type { DirectorCamera, DirectorObject, DirectorScene, DirectorVec3 } from "@/types/director";
import { addActor, quaternion } from "./scene-model";

export const layouts = ["single", "dialogue", "trio"] as const;
export type Layout = typeof layouts[number];
const positions: Record<Layout, [number, number, number][]> = {
  single: [[0, 0, 0]],
  dialogue: [[-0.86, 0, 70], [0.86, 0, -70]],
  trio: [[-1.05, 0.6, 35], [0, -1.1, 0], [1.05, 0, -35]],
};

function wide(aspect: string, count: number): DirectorCamera {
  const [w, h] = aspect.split(":").map(Number);
  return {
    id: "wide", position: [0, 1.5, Math.max(3.6, (count * 0.7 + 0.5) * h / w * 1.65)],
    look_at: { point: [0, 0.95, 0] }, vertical_fov: 40,
  };
}

export function arrange(scene: DirectorScene, layout: Layout): DirectorScene {
  const slots = positions[layout];
  let index = 0;
  const objects = scene.objects.map((obj): DirectorObject => {
    if (obj.kind !== "actor" || obj.hidden) return obj;
    const [x, z, yaw] = slots[index] ?? [index - slots.length + 1.8, -1, 0];
    index++;
    return { ...obj, position: [x, 0, z], rotation: quaternion([0, yaw, 0]) };
  });
  const main = wide(scene.aspect_ratio, index);
  const presets: DirectorCamera[] = [main];
  if (layout === "dialogue") {
    for (const side of [-1, 1]) {
      presets.push({
        id: side < 0 ? "shoulder-a" : "shoulder-b",
        position: [side * 1.72, 1.56, 0.46],
        look_at: { point: [-side * 0.52, 1.36, 0] }, vertical_fov: 35,
      });
    }
  }
  const remaining = scene.cameras.filter((c) => !presets.some((preset) => preset.id === c.id));
  return { ...scene, objects, cameras: [...presets, ...remaining], active_camera_id: main.id };
}

export function initialScene(aspect: string, assets: string[]): DirectorScene {
  const empty: DirectorScene = {
    schema_version: 1, aspect_ratio: aspect, objects: [], cameras: [], active_camera_id: "wide",
  };
  const names = [...new Set(assets.map((name) => name.normalize()))];
  const scene = names.reduce((state, name) => addActor(state, name), empty);
  return arrange(scene, names.length < 2 ? "single" : names.length === 2 ? "dialogue" : "trio");
}

export const props = ["box", "cylinder", "plane", "table", "chair", "wall", "door", "window"] as const;
type Piece = [DirectorVec3, DirectorVec3];
const shapes: Record<typeof props[number], Piece[]> = {
  box: [[[0, 0, 0], [1, 1, 1]]],
  cylinder: [[[0, 0, 0], [0.6, 1, 0.6]]],
  plane: [[[0, 0, -2], [4, 3, 1]]],
  wall: [[[0, 0, -2], [5, 3, 0.12]]],
  door: [[[0, 0, -1.9], [1, 2.2, 0.1]]],
  window: [[[0, 1, -1.9], [1.6, 1.2, 0.1]]],
  table: [[[0, 0.7, 0], [1.2, 0.07, 0.8]], [[0, 0, 0], [0.25, 0.7, 0.25]]],
  chair: [[[0, 0.4, 0], [0.5, 0.06, 0.5]], [[0, 0, 0], [0.4, 0.4, 0.4]], [[0, 0.46, -0.22], [0.5, 0.5, 0.06]]],
};

export function addProp(scene: DirectorScene, kind: typeof props[number], name: string): DirectorScene {
  const parts = shapes[kind];
  const group_id = parts.length > 1 ? MathUtils.generateUUID() : null;
  const objects = parts.map(([position, scale], index): DirectorObject => ({
    id: MathUtils.generateUUID(), group_id, name: group_id ? `${name} ${index + 1}` : name,
    kind: kind === "cylinder" || kind === "plane" ? kind : "box",
    position, scale, rotation: [0, 0, 0, 1],
  }));
  return { ...scene, objects: [...scene.objects, ...objects] };
}
