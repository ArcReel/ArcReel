import { Color, Euler, MathUtils, Quaternion, Vector3 } from "three";
import type {
  DirectorActor, DirectorObject, DirectorPose, DirectorQuaternion, DirectorScene, DirectorVec3,
} from "@/types/director";

export type Transform = Pick<DirectorObject, "position" | "rotation" | "scale">;
const palette = ["blue", "orange", "green", "purple", "crimson", "teal", "gold", "magenta"];

export function nextProxy(objects: DirectorObject[]) {
  const used = new Set(objects.flatMap((o) => o.proxy ? [o.proxy.toLowerCase()] : []));
  const available = palette.find((name) => !used.has(name));
  if (available) return available;
  for (let i = 1; ; i++) {
    const color = `#${new Color().setHSL((i * 0.618) % 1, 0.7, 0.38).getHexString()}`;
    if (!used.has(color)) return color;
  }
}

export function actorMapping(scene: DirectorScene) {
  return scene.objects.flatMap((o) => o.kind === "actor" && !o.hidden && o.asset
    ? [{ object_id: o.id, proxy: o.proxy, name: o.asset.name }] : []);
}

export function cloneScene(scene: DirectorScene, aspect: string, assets: string[]) {
  const copy = structuredClone(scene);
  copy.aspect_ratio = aspect;
  const names = new Set(assets.map((name) => name.normalize()));
  for (const obj of copy.objects) {
    if (!obj.asset) continue;
    const name = obj.asset.name.normalize();
    if (obj.kind === "actor" && names.has(name)) obj.asset.name = name;
    else obj.asset = null;
  }
  return copy;
}

export function degrees(rotation: DirectorQuaternion): DirectorVec3 {
  const { x, y, z } = new Euler().setFromQuaternion(new Quaternion(...rotation), "YXZ");
  return [MathUtils.radToDeg(x), MathUtils.radToDeg(y), MathUtils.radToDeg(z)];
}

export function quaternion([x, y, z]: DirectorVec3): DirectorQuaternion {
  return new Quaternion().setFromEuler(new Euler(
    MathUtils.degToRad(x), MathUtils.degToRad(y), MathUtils.degToRad(z), "YXZ",
  )).toArray();
}

export function addActor(scene: DirectorScene, name?: string): DirectorScene {
  const actor: DirectorActor = {
    id: MathUtils.generateUUID(), kind: "actor", proxy: nextProxy(scene.objects), pose: "stand",
    asset: name ? { type: "character", name: name.normalize() } : null,
    position: [0, 0, 0], rotation: [0, 0, 0, 1], scale: [1, 1, 1],
  };
  return { ...scene, objects: [...scene.objects, actor] };
}

export function setPose(scene: DirectorScene, id: string, pose: DirectorPose): DirectorScene {
  return { ...scene, objects: scene.objects.map((o) => o.id === id && o.kind === "actor" ? { ...o, pose } : o) };
}

export function duplicateObject(scene: DirectorScene, id: string): DirectorScene {
  const obj = scene.objects.find((o) => o.id === id);
  if (!obj) return scene;
  const copy = structuredClone(obj);
  copy.id = MathUtils.generateUUID();
  copy.group_id = null;
  copy.position[0] += 0.6;
  if (copy.kind === "actor") {
    copy.proxy = nextProxy(scene.objects);
    copy.asset = null;
  }
  return { ...scene, objects: [...scene.objects, copy] };
}

export function focusPoint(obj: DirectorObject): DirectorVec3 {
  const [x, y, z] = obj.position;
  const height = obj.kind === "actor" ? (obj.pose === "sit" ? 1.05 : 1.4) : 0.5;
  return [x, y + height * obj.scale[1], z];
}

export function removeObject(scene: DirectorScene, id: string): DirectorScene {
  const obj = scene.objects.find((o) => o.id === id);
  if (!obj) return scene;
  return {
    ...scene,
    objects: scene.objects.filter((o) => o.id !== id),
    cameras: scene.cameras.map((c) => c.look_at.object_id === id
      ? { ...c, look_at: { point: focusPoint(obj) } } : c),
  };
}

/** Apply the selected object's delta about its pivot, never the absolute transform of a sibling. */
export function transformObject(scene: DirectorScene, id: string, patch: Partial<Transform>): DirectorScene {
  const source = scene.objects.find((o) => o.id === id);
  if (!source) return scene;
  const next = { ...source, ...patch };
  const delta = new Quaternion(...next.rotation).multiply(new Quaternion(...source.rotation).invert());
  const scale = new Vector3(...next.scale).divide(new Vector3(...source.scale));
  const pivot = new Vector3(...source.position);
  return {
    ...scene,
    objects: scene.objects.map((obj) => {
      if (obj.id === id) return next;
      if (!source.group_id || obj.group_id !== source.group_id) return obj;
      return {
        ...obj,
        position: new Vector3(...obj.position).sub(pivot).multiply(scale).applyQuaternion(delta)
          .add(new Vector3(...next.position)).toArray(),
        scale: new Vector3(...obj.scale).multiply(scale).toArray(),
        rotation: new Quaternion(...obj.rotation).premultiply(delta).normalize().toArray(),
      };
    }),
  };
}
