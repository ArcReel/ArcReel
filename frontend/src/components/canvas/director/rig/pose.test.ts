import { Group, PerspectiveCamera, Vector3 } from "three";
import { describe, expect, it } from "vitest";
import type { DirectorActor, DirectorVec3 } from "@/types/director";
import { projectPose } from "../passes/pose";
import { solveIK } from "./ik";
import { actorRig, mirrorPose, poseFrame, resetPose, setJoint } from "./pose";

const actor: DirectorActor = {
  kind: "actor", id: "a", proxy: "orange", pose: "stand",
  position: [0, 0, 0], rotation: [0, 0, 0, 1], scale: [1, 1, 1],
};

describe("人偶局部骨架", () => {
  it.each(["stand", "sit", "walk"] as const)("%s 旧草稿确定性升级，缩放和转身后双脚仍着地", (pose) => {
    const subject = { ...actor, pose };
    const { joints } = poseFrame(subject);
    const emptyRig = { ...subject, rig: null };
    expect(actorRig(subject)).toEqual(actorRig(emptyRig));
    const root = new Group();
    root.rotation.y = Math.PI / 2;
    root.position.y = 0.35;
    for (const height of [0.6, 1.5]) {
      root.scale.set(0.75, height, 1.2);
      for (const foot of [joints.leftSole, joints.rightSole]) {
        expect(root.localToWorld(foot.clone()).y).toBeCloseTo(0.35, 6);
      }
    }
    expect(joints.pelvis.y).toBeCloseTo({ stand: 0.91, sit: 0.54, walk: 0.84 }[pose], 1);
    expect(joints.leftKnee.z).toBeCloseTo({ stand: 0.04, sit: 0.42, walk: 0.22 }[pose], 1);
    expect(joints.leftFoot.z - joints.rightFoot.z).toBeCloseTo(pose === "walk" ? 0.58 : 0, 1);
    expect(subject).not.toHaveProperty("rig");
  });

  it("镜像包含不对称走姿和躯干旋转，镜像两次还原", () => {
    const walk = setJoint({ ...actor, pose: "walk" }, "torso", [10, 30, -20]);
    const original = setJoint(walk, "leftShoulder", [-30, 25, 20]);
    const reflected = mirrorPose(original);
    const { leftHand } = poseFrame(original).joints;
    const { rightHand } = poseFrame(reflected).joints;
    expect(rightHand.distanceTo(new Vector3(-leftHand.x, leftHand.y, leftHand.z))).toBeLessThan(1e-8);
    expect(mirrorPose(reflected)).toEqual(original);
  });

  it("限位只影响所选关节；局部重置保留其他修改，完整重置回到基础姿势", () => {
    const a = setJoint(actor, "leftElbow", [-200, 8, 7]);
    const b = setJoint({ ...a, id: "b" }, "torso", [0, 30, 0]);
    expect(a.rig).toEqual({ leftElbow: [-150, 0, 0] });
    expect(poseFrame(a).joints.leftHand).not.toEqual(poseFrame(b).joints.leftHand);
    expect(poseFrame(a).joints.leftFoot).toEqual(poseFrame(b).joints.leftFoot);
    expect(resetPose(b, "leftElbow").rig).toEqual({ torso: [0, 30, 0] });
    expect(actorRig(resetPose(b))).toEqual(actorRig(actor));
    expect(actor).not.toHaveProperty("rig");
  });

  it("两个人反向站立时，手部 IK 在同一世界坐标握手，姿态图只显示前景手", () => {
    const camera = new PerspectiveCamera(60, 1, 0.1, 20);
    camera.position.set(0, 1.1, 3);
    const a = new Group();
    const b = new Group();
    a.position.z = -0.4;
    b.position.z = 0.4;
    b.rotation.y = Math.PI;
    const target = new Vector3(0, 1.1, 0);
    const turned = setJoint(actor, "torso", [0, 15, 0]);
    const first = solveIK(turned, "rightHand", a.worldToLocal(target.clone()).toArray());
    const second = solveIK({ ...actor, id: "b" }, "rightHand", b.worldToLocal(target.clone()).toArray());
    expect(a.localToWorld(poseFrame(first).joints.rightHand).distanceTo(target)).toBeLessThan(1e-6);
    expect(b.localToWorld(poseFrame(second).joints.rightHand).distanceTo(target)).toBeLessThan(1e-6);
    const { joints } = projectPose({
      width: 64, height: 64, camera, roots: new Map([["a", a], ["b", b]]),
      poses: new Map([["a", actorRig(first)], ["b", actorRig(second)]]),
    }, new Uint8Array(64 * 64).fill(2));
    expect(joints.a.rightHand.visible).toBe(false);
    expect(joints.b.rightHand.visible).toBe(true);
    expect(joints.a.rightHand.x).toBeCloseTo(joints.b.rightHand.x);
  });

  it.each(["leftFoot", "rightFoot"] as const)("%s 可抬脚，支撑脚不移动，局部重置恢复整条链", (foot) => {
    const target: DirectorVec3 = [foot === "leftFoot" ? 0.2 : -0.2, 0.28, 0.25];
    const raised = solveIK(actor, foot, target);
    const support = foot === "leftFoot" ? "rightFoot" : "leftFoot";
    expect(poseFrame(raised).joints[foot].distanceTo(new Vector3(...target))).toBeLessThan(1e-6);
    expect(poseFrame(raised).joints[support]).toEqual(poseFrame(actor).joints[support]);
    expect(actorRig(resetPose(raised, foot))).toEqual(actorRig(actor));
  });

  it("不可达和零距离目标保持有限角度及恒定骨长", () => {
    const { leftShoulder } = poseFrame(actor).joints;
    for (const target of [leftShoulder, new Vector3(20, 1, 12)]) {
      const { leftElbow, leftHand } = poseFrame(solveIK(actor, "leftHand", target.toArray())).joints;
      expect(leftShoulder.distanceTo(leftElbow)).toBeCloseTo(0.29);
      expect(leftElbow.distanceTo(leftHand)).toBeCloseTo(0.28);
    }
  });
});
