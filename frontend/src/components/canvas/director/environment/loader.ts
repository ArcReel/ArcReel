import {
  EquirectangularReflectionMapping, LoadingManager, Mesh, SRGBColorSpace, Texture,
  type BufferGeometry, type Group, type Material,
} from "three";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";
import type { DirectorShot } from "@/api/director";
import { API_BASE, throwIfNotOk, withAuth } from "@/api/transport";

export function importsEndpoint({ projectName, episode, resourceId }: DirectorShot) {
  return `/projects/${encodeURIComponent(projectName)}/episodes/${episode}/shots/${encodeURIComponent(resourceId)}/director/imports`;
}

export async function loadGLB(data: ArrayBuffer): Promise<Group> {
  const header = new DataView(data);
  const length = header.getUint32(12, true);
  if (header.getUint32(0, true) !== 0x46546c67 || header.getUint32(4, true) !== 2 ||
    header.getUint32(8, true) !== data.byteLength || header.getUint32(16, true) !== 0x4e4f534a ||
    length > 2 * 1024 * 1024) throw new Error("GLB");
  // Only the loader may create blob URLs from embedded buffer views. Reject even
  // blob: URIs supplied by the document, and never give the parser a base URL.
  JSON.parse(new TextDecoder().decode(new Uint8Array(data, 20, length)), (key, value: unknown) => {
    if (key === "uri" || key === "extensions" || key === "__proto__") throw new Error("GLB");
    return value;
  });
  const manager = new LoadingManager().setURLModifier((url) => {
    if (!url.startsWith("blob:")) throw new Error("GLB");
    return url;
  });
  let failed = false;
  manager.onError = () => { failed = true; };
  const { scene } = await new GLTFLoader(manager).parseAsync(data, "");
  if (failed) {
    disposeMedia(scene);
    throw new Error("GLB");
  }
  return scene;
}

export async function loadMedia(shot: DirectorShot, file: string, signal: AbortSignal): Promise<Group | Texture> {
  if (!/^[a-f0-9]{64}\.(glb|jpg|png)$/.test(file)) throw new Error("Media");
  const endpoint = `${importsEndpoint(shot)}/${file}`;
  const response = await fetch(API_BASE + endpoint, withAuth(endpoint, { signal, redirect: "error", mode: "same-origin" }));
  await throwIfNotOk(response, "Media");
  const data = await response.blob();
  if (data.size > 32 * 1024 * 1024) throw new Error("Media");
  signal.throwIfAborted();
  if (file.endsWith(".glb")) return loadGLB(await data.arrayBuffer());
  const bitmap = await createImageBitmap(data, { imageOrientation: "flipY" });
  const texture = new Texture(bitmap);
  texture.mapping = EquirectangularReflectionMapping;
  texture.colorSpace = SRGBColorSpace;
  texture.needsUpdate = true;
  return texture;
}

function isMesh(value: unknown): value is Mesh {
  return value instanceof Mesh;
}

function isTexture(value: unknown): value is Texture {
  return value instanceof Texture;
}

export function disposeMedia(media: Group | Texture) {
  const geometries = new Set<BufferGeometry>();
  const materials = new Set<Material>();
  const textures = new Set<Texture>();
  if (media instanceof Texture) textures.add(media);
  else media.traverse((child) => {
    if (!isMesh(child)) return;
    geometries.add(child.geometry);
    for (const material of [child.material].flat()) materials.add(material);
  });
  for (const geometry of geometries) geometry.dispose();
  for (const material of materials) {
    for (const value of Object.values(material)) if (isTexture(value)) textures.add(value);
    material.dispose();
  }
  for (const texture of textures) {
    texture.dispose();
    if (typeof ImageBitmap !== "undefined" && texture.image instanceof ImageBitmap) texture.image.close();
  }
}
