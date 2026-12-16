import {
  AnimationClip, QuaternionKeyframeTrack, Scene, VectorKeyframeTrack,
  type Group, type KeyframeTrack, type Mesh,
} from "three";
import type { DirectorScene } from "@/types/director";
import { shootingCamera, targetPoint } from "../camera-model";
import { captureSize } from "../capture";
import { evaluate } from "../motion/evaluate";
import { FPS } from "../motion/tracks";

export const MAX_DURATION_MS = 30_000;
export type RenderFrame = (scene: DirectorScene) => Promise<Blob>;

export function durationMs(scene: DirectorScene) {
  return scene.motion?.duration_ms ?? 5000;
}

export function frameCount(ms: number) {
  if (!Number.isInteger(ms) || ms <= 0 || ms > MAX_DURATION_MS) throw new RangeError("duration_ms");
  return Math.ceil(ms * FPS / 1000);
}

/** Sample from the immutable draft; never round a frame interval to milliseconds. */
function* samples(scene: DirectorScene) {
  const count = frameCount(durationMs(scene));
  for (let i = 0; i < count; i++) {
    yield { time_s: i / FPS, sample: evaluate(scene, i * 1000 / FPS) };
  }
}

export async function* renderFrames(scene: DirectorScene, render: RenderFrame, signal: AbortSignal) {
  for (const { sample } of samples(scene)) {
    signal.throwIfAborted();
    const png = await render(sample);
    signal.throwIfAborted();
    if (!png.size || png.type !== "image/png") throw new Error("PNG");
    yield png;
  }
}

function metadata(scene: DirectorScene) {
  return {
    schema_version: 1, unit: "m", axes: "RH +Y up, camera -Z, quaternion xyzw",
    blender_xyz: ["x", "-z", "y"], aspect_ratio: scene.aspect_ratio,
    resolution: captureSize(scene.aspect_ratio), active_camera_id: scene.active_camera_id,
    fps: FPS, duration_ms: durationMs(scene), markers_ms: scene.motion?.markers ?? [],
  };
}

/** glTF 2.0 core has no animated lens. Supply vertical FoV in degrees for every frame. */
export function cameraExchange(scene: DirectorScene) {
  return {
    ...metadata(scene),
    frames: Array.from(samples(scene), ({ time_s, sample }) => {
      const lens = shootingCamera(sample);
      return {
        time_s, position: lens.position.toArray(), rotation: lens.quaternion.toArray(),
        target: targetPoint(sample), vertical_fov_deg: lens.fov, near_m: lens.near, far_m: lens.far,
      };
    }),
  };
}

export async function exportGlb(world: Scene, scene: DirectorScene): Promise<Blob> {
  const stage = new Scene();
  stage.userData = metadata(scene);
  const lens = shootingCamera(evaluate(scene, 0));
  const visible = scene.objects.filter((o) => !o.hidden);
  // Only clone shooting-layer geometry. Do not traverse the transform gizmo (which
  // references the live camera), or export the editor camera, grid and lights.
  const groups: Group[] = [];
  for (const child of world.children) {
    if (!child.visible || !child.layers.test(lens.layers)) continue;
    if ((child as Group).isGroup) groups.push(child as Group);
    else if ((child as Mesh).isMesh) stage.add(child.clone());
  }
  // Unbound groups are the static set and crowd, never motion targets.
  for (const group of groups) {
    if (!group.userData.directorId) stage.add(group.clone());
  }
  const roots = visible.map((obj) => {
    const source = groups.find((node) => node.userData.directorId === obj.id);
    if (!source) throw new Error("Missing stage object");
    const node = source.clone();
    node.name = obj.name || obj.id;
    node.userData.directorId = obj.id;
    node.scale.fromArray(obj.scale);
    stage.add(node);
    return { node, positions: [] as number[], rotations: [] as number[] };
  });
  lens.name = scene.active_camera_id;
  stage.add(lens);
  const camera = { node: lens, positions: [] as number[], rotations: [] as number[] };
  const times: number[] = [];
  const fovs: number[] = [];
  for (const { time_s, sample } of samples(scene)) {
    times.push(time_s);
    const view = shootingCamera(sample);
    camera.positions.push(...view.position.toArray());
    camera.rotations.push(...view.quaternion.toArray());
    fovs.push(view.fov);
    let i = 0;
    for (const obj of sample.objects) {
      if (obj.hidden) continue;
      roots[i].positions.push(...obj.position);
      roots[i++].rotations.push(...obj.rotation);
    }
  }
  lens.userData.vertical_fov_deg = fovs;
  const tracks: KeyframeTrack[] = [];
  for (const { node, positions, rotations } of [...roots, camera]) {
    node.position.fromArray(positions);
    node.quaternion.fromArray(rotations);
    if (positions.some((v, i) => v !== positions[i % 3])) {
      tracks.push(new VectorKeyframeTrack(`${node.uuid}.position`, times, positions));
    }
    if (rotations.some((v, i) => v !== rotations[i % 4])) {
      tracks.push(new QuaternionKeyframeTrack(`${node.uuid}.quaternion`, times, rotations));
    }
  }
  const { GLTFExporter } = await import("three/addons/exporters/GLTFExporter.js");
  const result = await new GLTFExporter().parseAsync(stage, {
    binary: true, trs: true, animations: tracks.length ? [new AnimationClip("Previs", -1, tracks)] : [],
  });
  if (!(result instanceof ArrayBuffer)) throw new Error("GLB");
  return new Blob([result], { type: "model/gltf-binary" });
}
