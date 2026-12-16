import type { DirectorShot } from "@/api/director";
import { API_BASE, throwIfNotOk, withAuth } from "@/api/transport";
import type { DirectorScene } from "@/types/director";
import { captureSize } from "../capture";
import { browserMp4 } from "./browser-mp4";
import { durationMs, frameCount, renderFrames, type RenderFrame } from "./frame-renderer";

const MAX_SEQUENCE = 128 * 1024 ** 2;
const MAX_FRAME = 8 * 1024 ** 2;

async function serverMp4(shot: DirectorShot, scene: DirectorScene, body: Blob, signal: AbortSignal) {
  const [width, height] = captureSize(scene.aspect_ratio);
  const project = encodeURIComponent(shot.projectName);
  const id = encodeURIComponent(shot.resourceId);
  const endpoint = `/projects/${project}/episodes/${shot.episode}/shots/${id}/director/previs` +
    `?width=${width}&height=${height}&duration_ms=${durationMs(scene)}`;
  const response = await fetch(API_BASE + endpoint, withAuth(endpoint, { method: "POST", body, signal }));
  if (response.status === 413) throw new RangeError("sequence");
  await throwIfNotOk(response, "MP4");
  const video = await response.blob();
  if (!video.size || video.type !== "video/mp4") throw new Error("MP4");
  return video;
}

export async function encodePrevis(
  shot: DirectorShot, scene: DirectorScene, render: RenderFrame, signal: AbortSignal,
  onProgress?: (done: number) => void,
): Promise<Blob> {
  const count = frameCount(durationMs(scene));
  signal.throwIfAborted();
  let local = await browserMp4(...captureSize(scene.aspect_ratio)).catch(() => null);
  const stop = () => local?.close();
  signal.addEventListener("abort", stop, { once: true });
  // Retain a bounded sequence so a mid-export codec failure never requires
  // re-rendering from a possibly changed viewport.
  const parts: BlobPart[] = [];
  let size = 0;
  let index = 0;
  try {
    for await (const png of renderFrames(scene, render, signal)) {
      size += png.size + 4;
      if (png.size > MAX_FRAME || size > MAX_SEQUENCE) throw new RangeError("sequence");
      const length = new DataView(new ArrayBuffer(4));
      length.setUint32(0, png.size);
      parts.push(length, png);
      if (local) {
        try {
          await local.add(png, index);
        } catch {
          stop();
          local = null;
        }
      }
      signal.throwIfAborted();
      onProgress?.(++index);
    }
    const video = await local?.finish(count).catch(() => null);
    signal.throwIfAborted();
    if (video) return video;
  } finally {
    signal.removeEventListener("abort", stop);
    stop();
  }
  return serverMp4(shot, scene, new Blob(parts, { type: "application/octet-stream" }), signal);
}
