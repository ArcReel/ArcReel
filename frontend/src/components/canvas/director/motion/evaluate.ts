import { Box3, MathUtils, Quaternion, Ray, Vector3 } from "three";
import type { DirectorObject, DirectorScene, DirectorVec3 } from "@/types/director";
import { followPose } from "./follow";
import { FPS, type Property, type Track, type Values } from "./tracks";

/** Key times are integers, but a sample may be at a fractional export frame time. */
function sample<P extends Property>(track: Track<P>, ms: number): Values[P];
function sample(track: Track, ms: number): Values[Property] {
  const keys = track.keyframes;
  let low = 0;
  let high = keys.length;
  while (low < high) {
    const mid = (low + high) >>> 1;
    if (keys[mid].time_ms <= ms) low = mid + 1;
    else high = mid;
  }
  const a = keys[Math.max(0, low - 1)];
  const b = keys[low];
  if (!low || !b || track.interpolation === "step" || a.time_ms === ms) return a.value;
  const t = (ms - a.time_ms) / (b.time_ms - a.time_ms);
  const u = track.interpolation === "ease" ? MathUtils.smoothstep(t, 0, 1) : t;
  if (typeof a.value === "number" && typeof b.value === "number") return MathUtils.lerp(a.value, b.value, u);
  if (typeof a.value !== "number" && typeof b.value !== "number") {
    if (a.value.length === 4 && b.value.length === 4) {
      return new Quaternion(...a.value).slerp(new Quaternion(...b.value), u).normalize().toArray();
    }
    return new Vector3().fromArray(a.value).lerp(new Vector3().fromArray(b.value), u).toArray();
  }
  throw new TypeError("Inconsistent motion keyframes");
}

/** Always sample from the editable scene, never accumulate deltas between playhead updates. */
export function evaluate(scene: DirectorScene, timeMs: number): DirectorScene {
  const motion = scene.motion;
  if (!motion) return scene;
  const time = MathUtils.clamp(timeMs, 0, motion.duration_ms);
  const objects = new Map(scene.objects.map((o) => [o.id, o]));
  const follows = new Map(motion.follows.map((f) => [f.target_id, f]));
  const tracks = new Map<string, Track[]>();
  for (const track of motion.tracks) {
    const row = tracks.get(track.target_id);
    if (row) row.push(track);
    else tracks.set(track.target_id, [track]);
  }

  // Sample the subject at the stop time even when seeking directly past the end.
  // A follow overrides position and camera aim from its start, but never lens zoom.
  function follow(id: string, ms: number) {
    const f = follows.get(id);
    if (!f || ms < f.start_ms) return;
    const subject = objects.get(f.subject_id);
    if (subject) return followPose(f, objectAt(subject, Math.min(ms, f.end_ms)));
  }

  function objectAt(obj: DirectorObject, ms: number): DirectorObject {
    const next = { ...obj };
    for (const track of tracks.get(obj.id) ?? []) {
      if (track.property === "position") next.position = sample(track, ms);
      if (track.property === "rotation") next.rotation = sample(track, ms);
    }
    const pose = follow(obj.id, ms);
    if (pose) next.position = pose.position;
    return next;
  }

  return {
    ...scene,
    objects: scene.objects.map((o) => objectAt(o, time)),
    cameras: scene.cameras.map((camera) => {
      const next = { ...camera };
      for (const track of tracks.get(camera.id) ?? []) {
        if (track.property === "position") next.position = sample(track, time);
        if (track.property === "vertical_fov") next.vertical_fov = sample(track, time);
        if (track.property === "look_at") next.look_at = { point: sample(track, time) };
      }
      const pose = follow(camera.id, time);
      if (pose) {
        next.position = pose.position;
        next.look_at = { point: pose.point };
      }
      return next;
    }),
  };
}

/** Sweep camera/actor origins over one frame in each visible wall's local coordinates.
 * This is a preview warning, not a physics constraint or an export blocker. */
export function crossesWall(scene: DirectorScene, ms: number): boolean {
  if (!scene.objects.some((o) => !o.hidden && (o.kind === "plane" || o.kind === "box"))) return false;
  const now = evaluate(scene, ms);
  const prev = evaluate(scene, ms - 1000 / FPS);
  const paths: [DirectorVec3, DirectorVec3][] = [];
  now.cameras.forEach((c, i) => {
    if (c.id === scene.active_camera_id) paths.push([prev.cameras[i].position, c.position]);
  });
  now.objects.forEach((o, i) => {
    if (o.kind === "actor" && !o.hidden) paths.push([prev.objects[i].position, o.position]);
  });
  return now.objects.some((wall, i) => {
    if (wall.hidden || (wall.kind !== "plane" && wall.kind !== "box")) return false;
    const [width, height, depth] = wall.scale;
    const half = wall.kind === "plane" ? 0.01 : depth / 2;
    const box = new Box3(new Vector3(-width / 2, 0, -half), new Vector3(width / 2, height, half));
    const local = (point: DirectorVec3, obj: DirectorObject) => new Vector3(...point)
      .sub(new Vector3(...obj.position)).applyQuaternion(new Quaternion(...obj.rotation).invert());
    return paths.some(([from, to]) => {
      const start = local(from, prev.objects[i]);
      const end = local(to, wall);
      if (box.containsPoint(start) || box.containsPoint(end)) return true;
      if (start.equals(end)) return false;
      const ray = new Ray(start, end.clone().sub(start).normalize());
      const hit = ray.intersectBox(box, new Vector3());
      return hit !== null && hit.distanceToSquared(start) <= end.distanceToSquared(start);
    });
  });
}
