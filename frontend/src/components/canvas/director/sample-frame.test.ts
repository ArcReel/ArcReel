import { Group } from "three";
import { expect, it } from "vitest";
import { initialScene } from "./layout-presets";
import { withSampleTransforms } from "./sample-frame";

it("renders at the requested time and restores the playhead before PNG encoding completes", async () => {
  const scene = initialScene("16:9", ["甲", "乙"]);
  const [actor, extra] = scene.objects;
  extra.hidden = true;
  const live = new Group();
  live.position.set(1, 2, 3);
  const nodes = new Map([[actor.id, live]]);
  const image = withSampleTransforms(scene, nodes, () => Promise.resolve(live.position.toArray()));
  expect(live.position.toArray()).toEqual([1, 2, 3]);
  expect(await image).toEqual(actor.position);
  extra.hidden = false;
  expect(() => withSampleTransforms(scene, nodes, () => null)).toThrow();
  expect(live.position.toArray()).toEqual([1, 2, 3]);
});
