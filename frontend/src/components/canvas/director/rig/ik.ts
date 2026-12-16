import { Euler, MathUtils, Quaternion, Vector3 } from "three";
import type { DirectorActor, DirectorVec3 } from "@/types/director";
import { poseFrame, setJoint } from "./pose";
import { bendOffset, chains, limits, type Effector } from "./skeleton";

/** Two-link IK, actor-local metres. Only the resulting two local rotations persist. */
export function solveIK(actor: DirectorActor, end: Effector, target: DirectorVec3) {
  const { root, hinge, parent, bend, upper, lower } = chains[end];
  const { joints, torso } = poseFrame(actor);
  const delta = new Vector3(...target).sub(joints[root]);
  if (parent === "torso") delta.applyQuaternion(torso.invert());

  // Cosine rule projects distant targets onto the reach sphere; folding is
  // limited before aiming so a too-close target still points the right way.
  const cosine = (delta.lengthSq() - upper ** 2 - lower ** 2) / (2 * upper * lower);
  const flex = MathUtils.clamp(
    bend * MathUtils.radToDeg(Math.acos(MathUtils.clamp(cosine, -1, 1))),
    limits[hinge][0][0], limits[hinge][0][1],
  );
  const offset = bendOffset(end, flex);
  const vertical = Math.hypot(delta.y, delta.z);
  const pitch = vertical ? Math.atan2(-delta.z, -delta.y) : 0;
  const spread = Math.atan2(delta.x, vertical);
  // Undo the bent chain's own inclination before aiming its tip at the target.
  const aim = new Quaternion().setFromEuler(new Euler(pitch, 0, spread, "XZY"));
  aim.multiply(new Quaternion().setFromAxisAngle(new Vector3(1, 0, 0), -offset));
  const { x, y, z } = new Euler().setFromQuaternion(aim, "XZY");
  const rotated = setJoint(actor, root, [MathUtils.radToDeg(x), MathUtils.radToDeg(y), MathUtils.radToDeg(z)]);
  return setJoint(rotated, hinge, [flex, 0, 0]);
}
