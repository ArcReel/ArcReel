import { MathUtils, PerspectiveCamera, type Vector3 } from "three";
import type { DirectorCamera, DirectorScene, DirectorVec3 } from "@/types/director";
import { focusPoint } from "./scene-model";

// The default ground is a framing aid, not scene geometry for depth normalization.
export const FLOOR_LAYER = 2;

export function activeCamera(scene: DirectorScene) {
  return scene.cameras.find((c) => c.id === scene.active_camera_id) ?? scene.cameras[0];
}

export function targetPoint(scene: DirectorScene): DirectorVec3 {
  const target = activeCamera(scene).look_at;
  if (target.point) return target.point;
  const obj = scene.objects.find((o) => o.id === target.object_id);
  return obj ? focusPoint(obj) : [0, 1, 0];
}

export function shootingCamera(scene: DirectorScene) {
  const camera = activeCamera(scene);
  const [width, height] = scene.aspect_ratio.split(":").map(Number);
  const lens = new PerspectiveCamera(camera.vertical_fov, width / height, 0.02, 4000);
  lens.layers.enable(FLOOR_LAYER);
  lens.position.fromArray(camera.position);
  lens.lookAt(...targetPoint(scene));
  lens.updateMatrixWorld();
  return lens;
}

export function cameraFromView(view: PerspectiveCamera, target: Vector3): DirectorCamera {
  return {
    id: MathUtils.generateUUID(), vertical_fov: view.fov, position: view.position.toArray(),
    look_at: { point: target.toArray() },
  };
}
