import type { DirectorQuaternion, DirectorScene, DirectorVec3 } from "@/types/director";

export type Interpolation = "linear" | "ease" | "step";
export interface Values {
  position: DirectorVec3;
  rotation: DirectorQuaternion;
  look_at: DirectorVec3;
  vertical_fov: number;
}
export type Property = keyof Values;
export type Track<P extends Property = Property> = {
  [K in P]: {
    target_id: string;
    property: K;
    interpolation: Interpolation;
    keyframes: { time_ms: number; value: Values[K] }[];
  };
}[P];

export interface Follow {
  target_id: string;
  subject_id: string;
  start_ms: number;
  end_ms: number;
  distance: number;
  height: number;
  angle_deg: number;
  focus_height: number;
}

export interface DirectorMotion {
  schema_version: 1;
  duration_ms: number;
  tracks: Track[];
  follows: Follow[];
  markers: number[];
}

export const MAX_DURATION_MS = 600_000;
export const MAX_KEYS = 1024;
export const MAX_MARKERS = 256;
export const FPS = 24;

export function emptyMotion(duration_ms = 5000): DirectorMotion {
  return { schema_version: 1, duration_ms, tracks: [], follows: [], markers: [] };
}

/** Replace one independent channel. Deleting its last key restores the static value. */
export function setTrack(motion: DirectorMotion, next: Track): DirectorMotion {
  const tracks = motion.tracks.filter((t) => t.target_id !== next.target_id || t.property !== next.property);
  if (next.keyframes.length) tracks.push(next);
  return { ...motion, tracks };
}

/** Round once from the original times. Never merge two keys without the editor's consent. */
export function scaleMotion(motion: DirectorMotion, duration: number): DirectorMotion | null {
  if (!Number.isInteger(duration) || duration < 1 || duration > MAX_DURATION_MS) return null;
  const scale = (ms: number) => Math.round(ms * duration / motion.duration_ms);
  const next = structuredClone(motion);
  next.duration_ms = duration;
  next.markers = motion.markers.map(scale);
  if (new Set(next.markers).size !== next.markers.length) return null;
  for (const track of next.tracks) {
    let previous = -1;
    for (const key of track.keyframes) {
      key.time_ms = scale(key.time_ms);
      if (key.time_ms <= previous) return null;
      previous = key.time_ms;
    }
  }
  for (const follow of next.follows) {
    follow.start_ms = scale(follow.start_ms);
    follow.end_ms = scale(follow.end_ms);
    if (follow.start_ms >= follow.end_ms) return null;
  }
  return next;
}

/** Call after deleting an object or camera, before committing the edit to history. */
export function pruneMotion(scene: DirectorScene): DirectorScene {
  const motion = scene.motion;
  if (!motion) return scene;
  const ids = new Set([...scene.objects, ...scene.cameras].map((o) => o.id));
  const tracks = motion.tracks.filter((track) => ids.has(track.target_id));
  const follows = motion.follows.filter((f) => ids.has(f.target_id) && ids.has(f.subject_id));
  if (tracks.length === motion.tracks.length && follows.length === motion.follows.length) return scene;
  return { ...scene, motion: { ...motion, tracks, follows } };
}
