import { Vector3, type Object3D, type OrthographicCamera, type PerspectiveCamera } from "three";

export interface PoseRig {
  /** Tuples and vectors are local to the root. Object3D (e.g. Bone) uses its world transform. */
  joints: Readonly<Record<string, readonly [number, number, number] | Vector3 | Object3D>>;
  bones: readonly (readonly [from: string, to: string])[];
}

export interface PassFrame {
  camera: PerspectiveCamera | OrthographicCamera;
  width: number;
  height: number;
  mirror?: boolean;
  roots: ReadonlyMap<string, Object3D>;
  poses?: ReadonlyMap<string, PoseRig>;
}

interface Joint {
  /** Continuous pixel coordinates from the top left; depth is positive camera-space distance. */
  x: number;
  y: number;
  depth: number;
  visible: boolean;
}

/** Rasterize a round stroke at pixel centres, clipped to this instance's visible silhouette. */
function stroke(
  { width, height }: PassFrame, labels: Uint8Array, label: number, rgba: Uint8ClampedArray,
  a: Joint, b: Joint, radius: number,
) {
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  const lengthSquared = dx * dx + dy * dy;
  const left = Math.max(0, Math.floor(Math.min(a.x, b.x) - radius));
  const top = Math.max(0, Math.floor(Math.min(a.y, b.y) - radius));
  const right = Math.min(width, Math.ceil(Math.max(a.x, b.x) + radius));
  const bottom = Math.min(height, Math.ceil(Math.max(a.y, b.y) + radius));
  for (let y = top; y < bottom; y++) {
    for (let x = left; x < right; x++) {
      const i = y * width + x;
      if (labels[i] !== label) continue;
      const px = x + 0.5 - a.x;
      const py = y + 0.5 - a.y;
      const t = lengthSquared ? Math.min(1, Math.max(0, (px * dx + py * dy) / lengthSquared)) : 0;
      if ((px - dx * t) ** 2 + (py - dy * t) ** 2 <= radius * radius) {
        rgba[4 * i] = rgba[4 * i + 1] = rgba[4 * i + 2] = 255;
      }
    }
  }
}

export function projectPose(frame: PassFrame, labels: Uint8Array) {
  const { camera, width, height, roots, poses, mirror } = frame;
  camera.updateWorldMatrix(true, false);
  const joints = Object.create(null) as Record<string, Record<string, Joint>>;
  const rgba = new Uint8ClampedArray(labels.length * 4);
  for (let i = 3; i < rgba.length; i += 4) rgba[i] = 255;
  const radius = Math.max(1, Math.min(width, height) / 300);
  let label = 0;
  for (const [id, root] of roots) {
    label++;
    const rig = poses?.get(id);
    if (!rig) continue;
    const points = Object.create(null) as Record<string, Joint>;
    joints[id] = points;
    for (const [name, joint] of Object.entries(rig.joints)) {
      const p = "getWorldPosition" in joint
        ? joint.getWorldPosition(new Vector3())
        : root.localToWorld("isVector3" in joint ? joint.clone() : new Vector3(...joint));
      p.applyMatrix4(camera.matrixWorldInverse);
      const depth = -p.z;
      if (depth < camera.near || depth > camera.far) continue;
      p.applyMatrix4(camera.projectionMatrix);
      if (!Number.isFinite(p.x) || !Number.isFinite(p.y)) continue;
      const x = (1 + p.x) * width / 2;
      const y = (1 - p.y) * height / 2;
      const column = mirror ? width - 1 - Math.floor(x) : Math.floor(x);
      const visible = column >= 0 && column < width && y >= 0 && y < height
        && labels[Math.floor(y) * width + column] === label;
      points[name] = { x: mirror ? width - x : x, y, depth, visible };
    }
    for (const [from, to] of rig.bones) {
      if (points[from] && points[to]) {
        stroke(frame, labels, label, rgba, points[from], points[to], radius);
      }
    }
    for (const point of Object.values(points)) {
      stroke(frame, labels, label, rgba, point, point, 2 * radius);
    }
  }
  return { joints, rgba };
}
