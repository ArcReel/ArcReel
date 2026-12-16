import type { Object3D } from "three";
import { strToU8, zipSync } from "three/addons/libs/fflate.module.js";
import type { DirectorScene } from "@/types/director";
import type { captureDirectorPasses } from "./passes";

/** Ref callbacks run again after edits. Always use persistent scene order for RGB slots. */
export function orderedRoots(scene: DirectorScene, nodes: ReadonlyMap<string, Object3D>) {
  const roots = new Map<string, Object3D>();
  for (const object of scene.objects) {
    if (object.hidden || object.kind !== "actor") continue;
    const node = nodes.get(object.id);
    if (!node) throw new Error(`Missing actor ${object.id}`);
    roots.set(object.id, node);
  }
  return roots;
}

export async function controlArchive(
  scene: DirectorScene,
  frame: Awaited<ReturnType<typeof captureDirectorPasses>>,
) {
  const files: Record<string, Uint8Array> = {
    "control_depth.png": new Uint8Array(await frame.depth.arrayBuffer()),
    "control_pose.png": new Uint8Array(await frame.pose.arrayBuffer()),
  };
  const masks = [];
  for (const [index, mask] of frame.masks.entries()) {
    const filename = index === 0 ? "control_masks.png" : `control_masks_${index + 1}.png`;
    files[filename] = new Uint8Array(await mask.png.arrayBuffer());
    masks.push({
      filename,
      channels: Object.fromEntries(mask.ids.map((id, channel) => ["RGB"[channel], id])),
    });
  }
  files["shot.json"] = strToU8(JSON.stringify({
    scene,
    masks,
    depth_range_m: frame.depthRange,
    joints: frame.joints,
  }, null, 2));
  // PNGs are already compressed. Store without a second deflate pass on the UI thread.
  return new Blob([new Uint8Array(zipSync(files, { level: 0 }))], { type: "application/zip" });
}
