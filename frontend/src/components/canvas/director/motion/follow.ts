import { MathUtils, Quaternion, Vector3 } from "three";
import type { DirectorObject, DirectorVec3 } from "@/types/director";
import type { Follow } from "./tracks";

export function canFollow(follows: Follow[], target: string, subject: string): boolean {
  const parents = new Map(follows.map((f) => [f.target_id, f.subject_id]));
  const seen = new Set([target]);
  for (let id: string | undefined = subject; id; id = parents.get(id)) {
    if (seen.has(id)) return false;
    seen.add(id);
  }
  return true;
}

/** Actors face local +Z. Ignore pitch/roll so a bow doesn't pull the camera into the floor. */
export function followPose(f: Follow, subject: DirectorObject): { position: DirectorVec3; point: DirectorVec3 } {
  const forward = new Vector3(0, 0, 1).applyQuaternion(new Quaternion(...subject.rotation));
  const heading = Math.atan2(forward.x, forward.z) + MathUtils.degToRad(f.angle_deg);
  const [x, y, z] = subject.position;
  return {
    position: [x - Math.sin(heading) * f.distance, y + f.height, z - Math.cos(heading) * f.distance],
    point: [x, y + f.focus_height, z],
  };
}
