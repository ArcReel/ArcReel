import { Vector3 } from "three";
import type { DirectorCamera, DirectorObject, DirectorScene, DirectorVec3 } from "@/types/director";
import { targetPoint } from "../camera-model";
import { MAX_KEYS, type Interpolation, type Track } from "./tracks";

export const paths = ["line", "arc", "rectangle"] as const;
export const moves = ["push", "pull", "pan", "truck", "rise", "lower", "orbit"] as const;
export type Preset = typeof paths[number] | typeof moves[number];

// Paths are baked into ordinary, individually editable keys; no drawing state is persisted.
export function pathTrack(
  target_id: string, points: DirectorVec3[], duration: number, interpolation: Interpolation = "linear",
): Track<"position"> {
  const count = Math.min(points.length, duration + 1, MAX_KEYS);
  const keyframes = Array.from({ length: count }, (_, i) => {
    const u = i / Math.max(1, count - 1);
    const point = points[Math.round(u * (points.length - 1))];
    return { time_ms: Math.round(duration * u), value: new Vector3(...point).clampScalar(-1000, 1000).toArray() };
  });
  return { target_id, property: "position", interpolation, keyframes };
}

const up = new Vector3(0, 1, 0);
function arc(start: Vector3, center: Vector3, radians: number) {
  const offset = start.clone().sub(center);
  return Array.from({ length: 33 }, (_, i) =>
    offset.clone().applyAxisAngle(up, radians * i / 32).add(center).toArray());
}

/** Presets replace a single property over the clip, without touching other targets or zoom. */
export function preset(
  scene: DirectorScene, subject: DirectorObject | DirectorCamera, kind: Preset, duration: number,
): Track<"position" | "look_at"> {
  const start = new Vector3(...subject.position);
  const path = (points: DirectorVec3[]) => pathTrack(subject.id, points, duration);
  const offset = (x: number, y: number, z: number) => start.clone().add(new Vector3(x, y, z)).toArray();
  if (kind === "rectangle") {
    return path([subject.position, offset(2, 0, 0), offset(2, 0, 2), offset(0, 0, 2), subject.position]);
  }
  if (kind === "arc") return path(arc(start, new Vector3(...offset(1, 0, 0)), Math.PI));
  if (kind === "line" || !("look_at" in subject)) return path([subject.position, offset(2, 0, 0)]);
  const aim = new Vector3(...targetPoint({ ...scene, active_camera_id: subject.id }));
  if (kind === "orbit") return path(arc(start, aim, Math.PI));
  if (kind === "pan") return { ...path(arc(aim, start, Math.PI / 3)), property: "look_at" };
  const direction = aim.sub(start);
  if (kind === "truck") direction.cross(up).normalize().multiplyScalar(2);
  else if (kind === "rise" || kind === "lower") direction.set(0, kind === "rise" ? 1 : -1, 0);
  else direction.multiplyScalar(kind === "push" ? 0.5 : -0.5);
  return path([subject.position, start.add(direction).toArray()]);
}
