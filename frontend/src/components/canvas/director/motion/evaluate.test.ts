import { expect, it } from "vitest";
import type { DirectorScene } from "@/types/director";
import { initialScene } from "../layout-presets";
import { degrees } from "../scene-model";
import { evaluate, crossesWall } from "./evaluate";
import { canFollow } from "./follow";
import { preset, pathTrack } from "./paths";
import { pruneMotion, scaleMotion, type DirectorMotion } from "./tracks";

function shot(): DirectorScene {
  const scene = initialScene("16:9", ["A", "B"]);
  scene.objects.forEach((obj, i) => {
    obj.id = i ? "b" : "a";
    obj.rotation = [0, 0, 0, 1];
    obj.position = [0, 0, 0];
  });
  scene.cameras = [{ id: "wide", position: [0, 2, 4], vertical_fov: 40, look_at: { point: [0, 1, 0] } }];
  scene.motion = {
    schema_version: 1, duration_ms: 1000, markers: [100, 900], follows: [],
    tracks: [
      pathTrack("a", [[0, 0, 0], [4, 0, 0]], 1000),
      pathTrack("b", [[0, 0, 0], [0, 0, -4]], 1000, "ease"),
      { target_id: "a", property: "rotation", interpolation: "linear", keyframes: [
        { time_ms: 0, value: [0, 0, 0, 1] }, { time_ms: 1000, value: [0, 1, 0, 0] },
      ] },
      { target_id: "wide", property: "vertical_fov", interpolation: "step", keyframes: [
        { time_ms: 0, value: 40 }, { time_ms: 500, value: 65 },
      ] },
    ],
  };
  return scene;
}

const follow = {
  target_id: "wide", subject_id: "a", distance: 3, height: 2, angle_deg: 0,
  focus_height: 1.4, start_ms: 100, end_ms: 500,
};

it("同时求值两人和镜头，球面插值、缓动与阶跃均按绝对时间，不改草稿", () => {
  const scene = shot();
  const saved = structuredClone(scene);
  const quarter = evaluate(scene, 250);
  expect(quarter.objects[0].position).toEqual([1, 0, 0]);
  expect(degrees(quarter.objects[0].rotation)[1]).toBeCloseTo(45);
  expect(quarter.objects[1].position[2]).toBeCloseTo(-0.625);
  expect(quarter.cameras[0].vertical_fov).toBe(40);
  expect(evaluate(scene, 500).cameras[0].vertical_fov).toBe(65);
  expect(evaluate(scene, 2000).objects[0].position[0]).toBe(4);
  expect(evaluate(scene, 250)).toEqual(quarter);
  expect(scene).toEqual(saved);
});

it("跟随按人物水平朝向偏移，结束后冻结位置和注视点；跳转与逐帧播放一致", () => {
  const scene = shot();
  scene.motion!.follows = [follow];
  expect(evaluate(scene, 50).cameras[0].position).toEqual([0, 2, 4]);
  const end = evaluate(scene, 500).cameras[0];
  expect(end.position[0]).toBeCloseTo(-1);
  expect(end.position[1]).toBe(2);
  expect(end.position[2]).toBeCloseTo(0);
  expect(end.look_at.point).toEqual([2, 1.4, 0]);
  let frame = scene;
  for (let ms = 0; ms <= 1000; ms += 25) frame = evaluate(frame, ms);
  expect(frame.cameras[0]).toEqual(end);
  expect(frame).toEqual(evaluate(scene, 1000));
});

it("跟随链不依赖声明顺序，并阻止成环", () => {
  const scene = shot();
  const follows = [follow, { ...follow, target_id: "a", subject_id: "b", height: 0 }];
  scene.motion!.follows = follows;
  expect(canFollow(follows, "b", "a")).toBe(false);
  expect(canFollow(follows, "wide", "b")).toBe(true);
  expect(evaluate(scene, 500).cameras[0].look_at.point).toEqual([0, 1.4, -5]);
});

it("删除被跟随的人物时保留其他轨道及标记，原始场景仍可撤销", () => {
  const scene = shot();
  scene.motion!.follows = [follow];
  const next = pruneMotion({ ...scene, objects: scene.objects.slice(1) });
  expect(next.motion?.tracks.map((track) => track.target_id)).toEqual(["b", "wide"]);
  expect(next.motion?.markers).toEqual([100, 900]);
  expect(next.motion?.follows).toEqual([]);
  expect(scene.motion?.follows).toEqual([follow]);
});

it("绕拍半圈保持水平半径，推拉不变焦，摇镜不移动机位", () => {
  const scene = shot();
  const camera = scene.cameras[0];
  const move = (kind: "orbit" | "push" | "pull" | "pan", ms: number) => {
    scene.motion!.tracks = [preset(scene, camera, kind, 1000)];
    return evaluate(scene, ms).cameras[0];
  };
  expect(move("orbit", 500).position[0]).toBeCloseTo(4);
  expect(move("orbit", 1000).position[2]).toBeCloseTo(-4);
  expect(move("push", 1000).position[2]).toBeLessThan(4);
  expect(move("pull", 1000).position[2]).toBeGreaterThan(4);
  expect(move("push", 1000).vertical_fov).toBe(40);
  expect(move("pan", 1000).position).toEqual(camera.position);
  expect(move("pan", 1000).look_at).not.toEqual(camera.look_at);
});

it("手绘采样分配不重复的毫秒，矩形闭合，圆弧偏离直线", () => {
  const scene = shot();
  const actor = scene.objects[0];
  const draw = pathTrack("a", [[0, 0, 0], [1, 0, 2], [2, 0, 3], [4, 0, 0]], 2);
  expect(draw.keyframes.map((k) => k.time_ms)).toEqual([0, 1, 2]);
  expect(draw.keyframes.at(-1)?.value).toEqual([4, 0, 0]);
  const rectangle = preset(scene, actor, "rectangle", 1000);
  expect(rectangle.keyframes.at(-1)?.value).toEqual(actor.position);
  const arc = preset(scene, actor, "arc", 1000);
  expect(arc.keyframes.some((k) => k.value[2] !== 0)).toBe(true);
});

it("缩放同时修改关键帧、标记与跟随区间，毫秒冲突不静默吞帧", () => {
  const motion: DirectorMotion = { ...shot().motion!, follows: [follow] };
  const scaled = scaleMotion(motion, 2000)!;
  expect(scaled.markers).toEqual([200, 1800]);
  expect(scaled.follows[0]).toMatchObject({ start_ms: 200, end_ms: 1000 });
  expect(scaled.tracks[0].keyframes[1].time_ms).toBe(2000);
  expect(scaleMotion({ ...motion, markers: [1, 2] }, 100)).toBeNull();
  expect(motion.duration_ms).toBe(1000);
});

it("相邻帧跨过薄墙也告警，隐藏墙体不告警", () => {
  const scene = shot();
  scene.objects.push({
    kind: "plane", id: "wall", position: [0, 0, 3], rotation: [0, 0, 0, 1], scale: [3, 4, 1],
  });
  scene.motion!.tracks = [pathTrack("wide", [[0, 2, 4], [0, 2, 2]], 30)];
  expect(crossesWall(scene, 30)).toBe(true);
  scene.objects[2].hidden = true;
  expect(crossesWall(scene, 30)).toBe(false);
});
