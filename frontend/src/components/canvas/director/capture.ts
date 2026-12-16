import { SRGBColorSpace, Vector4, WebGLRenderTarget, type Scene, type WebGLRenderer } from "three";
import type { DirectorScene } from "@/types/director";
import type { CompositionRef, DirectorPreview } from "@/api/director";
import { shootingCamera } from "./camera-model";

export interface Candidate {
  scene: DirectorScene;
  digest: string;
  preview: DirectorPreview | null;
  fingerprint: string;
  mapping: CompositionRef["mapping"];
  image: Blob;
  url: string;
}

export function isCurrent(candidate: Candidate, scene: DirectorScene, digest: string | null) {
  return candidate.digest === digest && JSON.stringify(candidate.scene) === JSON.stringify(scene);
}

export function captureSize(aspect: string, maxSide = 1280): [number, number] {
  const [w, h] = aspect.split(":").map(Number);
  if (![w, h].every((n) => Number.isSafeInteger(n) && n > 0)) throw new RangeError(aspect);
  let a = w, b = h;
  while (b) [a, b] = [b, a % b];
  // Scale the reduced ratio by a whole number, even for ultrawide shots.
  const scale = Math.floor(maxSide / Math.max(w / a, h / a));
  if (!scale) throw new RangeError(aspect);
  return [(w / a) * scale, (h / a) * scale];
}

export function withOutputTarget<T>(gl: WebGLRenderer, aspect: string, draw: (target: WebGLRenderTarget) => T) {
  const previous = gl.getRenderTarget();
  const viewport = gl.getViewport(new Vector4());
  const scissor = gl.getScissor(new Vector4());
  const clipped = gl.getScissorTest();
  const target = new WebGLRenderTarget(...captureSize(aspect), { colorSpace: SRGBColorSpace });
  try {
    // Render targets own their pixel viewport. setViewport would multiply by screen DPR.
    gl.setScissorTest(false);
    gl.setRenderTarget(target);
    return draw(target);
  } finally {
    gl.setRenderTarget(previous);
    gl.setViewport(viewport);
    gl.setScissor(scissor);
    gl.setScissorTest(clipped);
    target.dispose();
  }
}

export function capturePNG(gl: WebGLRenderer, world: Scene, scene: DirectorScene): Promise<Blob> {
  const canvas = document.createElement("canvas");
  [canvas.width, canvas.height] = captureSize(scene.aspect_ratio);
  const ctx = canvas.getContext("2d");
  if (!ctx || gl.getContext().isContextLost()) throw new Error("WebGL 2");
  const { width, height } = canvas;
  const pixels = new Uint8Array(width * height * 4);
  withOutputTarget(gl, scene.aspect_ratio, (target) => {
    gl.render(world, shootingCamera(scene));
    gl.readRenderTargetPixels(target, 0, 0, width, height, pixels);
  });
  if (gl.getContext().isContextLost()) throw new Error("WebGL 2");
  const frame = ctx.createImageData(width, height);
  const stride = width * 4;
  for (let y = 0; y < height; y++) {
    frame.data.set(pixels.subarray(y * stride, (y + 1) * stride), (height - 1 - y) * stride);
  }
  ctx.putImageData(frame, 0, 0);
  return new Promise((resolve, reject) => {
    canvas.toBlob((blob) => blob ? resolve(blob) : reject(new Error("PNG")), "image/png");
  });
}
