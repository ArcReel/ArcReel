import { MathUtils } from "three";
import type { DirectorActor, DirectorPose, DirectorVec3 } from "@/types/director";
import type { PoseRig } from "../passes/pose";
import { bendOffset, chains, forward, joints, limits, type Angles, type Effector, type Joint } from "./skeleton";

/** P1 scenes need no write-back. Missing joints inherit the named preset. */
function preset(pose: DirectorPose): Angles {
  const sit = pose === "sit";
  const walk = pose === "walk";
  const knee = sit ? 82 : walk ? 22 : 11;
  const hip = sit ? -82 : -MathUtils.radToDeg(bendOffset("leftFoot", knee));
  const stride = walk ? 21 : 0;
  const elbow = sit ? -65 : -12;
  return {
    torso: [0, 0, 0], head: [0, 0, 0],
    leftShoulder: [sit ? -14 : walk ? 30 : 0, 0, 6], leftElbow: [elbow, 0, 0],
    rightShoulder: [sit ? -14 : walk ? -32 : 0, 0, -6], rightElbow: [elbow, 0, 0],
    leftHip: [hip - stride, 0, 0], leftKnee: [knee, 0, 0],
    rightHip: [hip + stride, 0, 0], rightKnee: [knee, 0, 0],
  };
}

function bounded(name: Joint, value: DirectorVec3): DirectorVec3 {
  const axis = (i: number) => MathUtils.clamp(value[i], limits[name][i][0], limits[name][i][1]) || 0;
  return [axis(0), axis(1), axis(2)];
}

export function jointAngles(actor: DirectorActor): Angles {
  const angles = preset(actor.pose);
  for (const name of joints) {
    const override = actor.rig?.[name];
    if (override) angles[name] = bounded(name, override);
  }
  return angles;
}

export function poseFrame(actor: DirectorActor) {
  return forward(jointAngles(actor));
}

export function actorRig(actor: DirectorActor): PoseRig {
  const { joints, bones } = poseFrame(actor);
  return { joints, bones };
}

function withAngles(actor: DirectorActor, angles: Angles): DirectorActor {
  const base = preset(actor.pose);
  const rig: Partial<Angles> = {};
  for (const name of joints) {
    if (angles[name].some((angle, i) => angle !== base[name][i])) rig[name] = angles[name];
  }
  return { ...actor, rig: Object.keys(rig).length ? rig : null };
}

export function setJoint(actor: DirectorActor, name: Joint, value: DirectorVec3) {
  return withAngles(actor, { ...jointAngles(actor), [name]: bounded(name, value) });
}

export function resetPose(actor: DirectorActor, name?: Joint | Effector): DirectorActor {
  if (!name) return { ...actor, rig: null };
  const base = preset(actor.pose);
  const angles = jointAngles(actor);
  if (isEffector(name)) {
    const { root, hinge } = chains[name];
    angles[root] = base[root];
    angles[hinge] = base[hinge];
  } else {
    angles[name] = base[name];
  }
  return withAngles(actor, angles);
}

export function isEffector(name: Joint | Effector): name is Effector {
  return name in chains;
}

const opposite: Record<Joint, Joint> = {
  torso: "torso", head: "head",
  leftShoulder: "rightShoulder", rightShoulder: "leftShoulder",
  leftElbow: "rightElbow", rightElbow: "leftElbow",
  leftHip: "rightHip", rightHip: "leftHip",
  leftKnee: "rightKnee", rightKnee: "leftKnee",
};

export function mirrorPose(actor: DirectorActor) {
  const source = jointAngles(actor);
  const mirrored = preset(actor.pose);
  for (const name of joints) {
    const [x, y, z] = source[opposite[name]];
    mirrored[name] = [x, -y || 0, -z || 0];
  }
  return withAngles(actor, mirrored);
}
