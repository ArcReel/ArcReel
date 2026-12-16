import { describe, expect, it } from "vitest";
import { initialScene, arrange } from "./layout-presets";
import { cloneScene, duplicateObject, removeObject, transformObject, setPose, actorMapping } from "./scene-model";
import { createHistory, editHistory } from "./director-store";

describe("片场编辑", () => {
  it("保留衍生名，跨镜复制按 NFC 匹配，未引用角色解除绑定，源片场不变", () => {
    const scene = initialScene("16:9", ["林晚/外套", "A\u0301", "顾辰"]);
    const copy = cloneScene(scene, "9:16", ["林晚/外套", "Á"]);
    expect(copy.aspect_ratio).toBe("9:16");
    expect(actorMapping(copy).map((a) => a.name)).toEqual(["林晚/外套", "Á"]);
    copy.objects[0].position[0] = 100;
    copy.cameras[0].position[0] = 100;
    expect(scene.objects[0].position[0]).not.toBe(100);
    expect(scene.cameras[0].position[0]).not.toBe(100);
    expect(actorMapping(scene)).toHaveLength(3);
  });

  it("坐姿和走姿不改变足底坐标，复制人偶使用新颜色且不自动重复绑定", () => {
    const scene = initialScene("16:9", ["甲", "乙"]);
    const [a] = scene.objects;
    const sit = setPose(scene, a.id, "sit");
    expect(sit.objects[0]).toMatchObject({ position: a.position, pose: "sit" });
    const copy = duplicateObject(setPose(sit, a.id, "walk"), a.id);
    expect(copy.objects[0]).toMatchObject({ position: a.position, pose: "walk" });
    expect(new Set(copy.objects.map((o) => o.id)).size).toBe(3);
    expect(new Set(copy.objects.map((o) => o.kind === "actor" && o.proxy)).size).toBe(3);
    expect(actorMapping(copy)).toHaveLength(2);
  });

  it("删除注视对象时改用删除前的固定目标，不留下悬空机位", () => {
    const scene = arrange(initialScene("16:9", ["甲", "乙"]), "dialogue");
    const [a] = scene.objects;
    scene.cameras[0].look_at = { object_id: a.id };
    const next = removeObject(scene, a.id);
    expect(next.cameras[0].look_at).toEqual({ point: [a.position[0], expect.any(Number), a.position[2]] });
    expect(next.objects).toHaveLength(1);
  });

  it("删除角色同时清理它的运动和跟随关系，撤销时完整恢复", () => {
    const scene = initialScene("16:9", ["甲", "乙"]);
    const target_id = scene.objects[0].id;
    scene.motion = {
      schema_version: 1, duration_ms: 5000, markers: [2000],
      tracks: [{ target_id, property: "position", interpolation: "linear",
        keyframes: [{ time_ms: 0, value: [0, 0, 1] }, { time_ms: 5000, value: [1, 0, 1] }] }],
      follows: [{ subject_id: target_id, target_id: scene.active_camera_id, start_ms: 0, end_ms: 5000,
        distance: 3, height: 1, focus_height: 1, angle_deg: 0 }],
    };
    const next = editHistory(createHistory(scene), { type: "edit", scene: removeObject(scene, target_id) });
    expect(next.scene.motion).toMatchObject({ tracks: [], follows: [], markers: [2000] });
    expect(editHistory(next, { type: "undo" }).scene.motion?.tracks).toHaveLength(1);
  });

  it("编组平移整组，一次撤销与重做恢复完整变换，分支清空重做", () => {
    const scene = initialScene("16:9", ["甲", "乙"]);
    for (const o of scene.objects) o.group_id = "pair";
    const [a, b] = scene.objects;
    const moved = transformObject(scene, a.id, { position: [a.position[0] + 2, 0, 0] });
    expect(moved.objects[1].position[0]).toBeCloseTo(b.position[0] + 2);
    const edited = editHistory(createHistory(scene), { type: "edit", scene: moved });
    const undone = editHistory(edited, { type: "undo" });
    expect(undone.scene).toEqual(scene);
    expect(editHistory(undone, { type: "redo" }).scene).toEqual(moved);
    expect(editHistory(undone, { type: "edit", scene: removeObject(scene, a.id) }).future).toHaveLength(0);
  });
});
