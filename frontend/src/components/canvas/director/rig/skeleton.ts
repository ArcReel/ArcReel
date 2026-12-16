/**
 * ArcReel contributors, AGPL-3.0 (see LICENSE and NOTICE).
 * Original procedural mannequin based on ArcReel's ActorProxy dimensions;
 * no imported mesh, skeleton, or animation data. Rig v1 belongs to scene v1.
 */
import { Euler, MathUtils, Quaternion, Vector3 } from "three";
import type { DirectorVec3 } from "@/types/director";
import contract from "./limits.json";

export const limits = contract.joints;
export type Joint = keyof typeof limits;
export const joints = Object.keys(limits) as Joint[];
export type Angles = Record<Joint, DirectorVec3>;

const arm = { upper: 0.29, lower: 0.28, bend: -1, parent: "torso" } as const;
const leg = { upper: 0.43, lower: 0.395, bend: 1, parent: "pelvis" } as const;
export const chains = {
  leftHand: { ...arm, root: "leftShoulder", hinge: "leftElbow" },
  rightHand: { ...arm, root: "rightShoulder", hinge: "rightElbow" },
  leftFoot: { ...leg, root: "leftHip", hinge: "leftKnee" },
  rightFoot: { ...leg, root: "rightHip", hinge: "rightKnee" },
} as const;
export type Effector = keyof typeof chains;
export const effectors = Object.keys(chains) as Effector[];

/** Inclination of the root-to-tip vector for an unrotated root and a bent hinge. */
export function bendOffset(end: Effector, degrees: number) {
  const { upper, lower } = chains[end];
  const radians = MathUtils.degToRad(degrees);
  return Math.atan2(lower * Math.sin(radians), upper + lower * Math.cos(radians));
}

const bones = [
  ["pelvis", "chest"], ["chest", "head"], ["head", "nose"],
  ...effectors.flatMap((end) => {
    const { parent, root, hinge } = chains[end];
    return [[parent === "torso" ? "chest" : "pelvis", root], [root, hinge], [hinge, end]] as const;
  }),
  ["leftFoot", "leftSole"], ["rightFoot", "rightSole"],
] as const;

// XZY: twist (Y) is about the bone's resting axis; spread (Z), then pitch (X).
function rotation([x, y, z]: DirectorVec3) {
  return new Quaternion().setFromEuler(new Euler(
    MathUtils.degToRad(x), MathUtils.degToRad(y), MathUtils.degToRad(z), "XZY",
  ));
}

export const ankleHeight = 0.085;

export function forward(angles: Angles) {
  const torso = rotation(angles.torso);
  const head = torso.clone().multiply(rotation(angles.head));
  const points: Record<string, Vector3> = {
    pelvis: new Vector3(),
    chest: new Vector3(0, 0.45, 0).applyQuaternion(torso),
    head: new Vector3(0, 0.71, 0).applyQuaternion(torso),
    leftHip: new Vector3(0.118, 0, 0),
    rightHip: new Vector3(-0.118, 0, 0),
    leftShoulder: new Vector3(0.2, 0.45, 0).applyQuaternion(torso),
    rightShoulder: new Vector3(-0.2, 0.45, 0).applyQuaternion(torso),
  };
  points.nose = new Vector3(0, -0.01, 0.155).applyQuaternion(head).add(points.head);
  for (const end of effectors) {
    const { root, hinge, parent, upper, lower } = chains[end];
    const q = rotation(angles[root]);
    if (parent === "torso") q.premultiply(torso);
    points[hinge] = new Vector3(0, -upper, 0).applyQuaternion(q).add(points[root]);
    q.multiply(rotation(angles[hinge]));
    points[end] = new Vector3(0, -lower, 0).applyQuaternion(q).add(points[hinge]);
  }

  // Ground the lower sole before applying the actor's world transform exactly once.
  points.leftSole = points.leftFoot.clone().setY(points.leftFoot.y - ankleHeight);
  points.rightSole = points.rightFoot.clone().setY(points.rightFoot.y - ankleHeight);
  const floor = Math.min(points.leftSole.y, points.rightSole.y);
  for (const point of Object.values(points)) point.y -= floor;
  return { joints: points, bones, torso, head };
}
