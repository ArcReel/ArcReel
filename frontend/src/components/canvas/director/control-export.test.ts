import { Group } from "three";
import { strFromU8, unzipSync } from "three/addons/libs/fflate.module.js";
import { expect, it } from "vitest";
import { initialScene } from "./layout-presets";
import { controlArchive, orderedRoots } from "./control-export";

it("keeps the shot order rather than React ref order and preserves RGB page boundaries", async () => {
  const scene = initialScene("16:9", ["林晚", "顾辰", "苏云", "路人", "隐藏"]);
  scene.objects[4].hidden = true;
  const nodes = new Map([...scene.objects].reverse().map((object) => [object.id, new Group()] as const));
  const roots = orderedRoots(scene, nodes);
  const ids = scene.objects.slice(0, 4).map((object) => object.id);
  expect([...roots.keys()]).toEqual(ids);
  const image = new Blob([Uint8Array.of(1, 2, 3)]);
  const archive = await controlArchive(scene, {
    depth: image, depthRange: [1, 8], pose: image, joints: {},
    masks: [{ ids: ids.slice(0, 3), png: image }, { ids: ids.slice(3), png: image }],
  });
  const files = unzipSync(new Uint8Array(await archive.arrayBuffer()));
  expect(Object.keys(files).sort()).toEqual([
    "control_depth.png", "control_masks.png", "control_masks_2.png", "control_pose.png", "shot.json",
  ]);
  const manifest = JSON.parse(strFromU8(files["shot.json"]));
  expect(manifest.masks[0].channels).toEqual({ R: ids[0], G: ids[1], B: ids[2] });
  expect(manifest.masks[1].channels).toEqual({ R: ids[3] });
  expect(manifest.scene).toEqual(scene);
  nodes.delete(ids[1]);
  expect(() => orderedRoots(scene, nodes)).toThrow();
});
