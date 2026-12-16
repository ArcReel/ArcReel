import { depthPixels, type DepthRange } from "./depth";
import { maskPixels } from "./mask";
import { projectPose } from "./pose";
import { readVisibility, type VisibilityFrame } from "./visibility";

export interface DirectorPassOptions extends VisibilityFrame {
  /** Optional fixed linear bounds in scene units. Defaults to the visible surfaces. */
  depthRange?: DepthRange;
}

/**
 * Capture the caller's current camera projection and opaque meshes, without advancing time.
 * Supply the same aspect and camera layers as the shot. Map insertion order fixes RGB
 * slots, three roots per PNG. Unmapped meshes occlude but never occupy a slot.
 * Pose is a white skeleton on black, not a provider-specific pose encoding.
 */
export async function captureDirectorPasses(options: DirectorPassOptions) {
  const { width, height, roots, depthRange } = options;
  const ids = [...roots.keys()];
  const { labels, distances } = readVisibility(options);
  const depth = depthPixels(distances, depthRange);
  const pose = projectPose(options, labels);
  // Snapshot all live inputs before the first await. Reuse a single encoding surface,
  // so extra mask pages don't keep a full-size canvas per group alive.
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const context = canvas.getContext("2d");
  if (!context) throw new Error("Canvas 2D unavailable");
  const encode = (rgba: Uint8ClampedArray<ArrayBuffer>) => {
    context.putImageData(new ImageData(rgba, width, height), 0, 0);
    return new Promise<Blob>((resolve, reject) => {
      canvas.toBlob((blob) => {
        if (blob) resolve(blob);
        else reject(new Error("PNG encoding failed"));
      }, "image/png");
    });
  };
  const masks: { ids: string[]; png: Blob }[] = [];
  for (let i = 0; i < ids.length; i += 3) {
    masks.push({ ids: ids.slice(i, i + 3), png: await encode(maskPixels(labels, i)) });
  }
  return {
    depth: await encode(depth.rgba),
    depthRange: depth.range,
    pose: await encode(pose.rgba),
    joints: pose.joints,
    masks,
  };
}
