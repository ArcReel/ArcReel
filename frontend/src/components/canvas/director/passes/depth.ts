export type DepthRange = readonly [near: number, far: number];

function visibleRange(distances: Float32Array): DepthRange {
  let near = Infinity;
  let far = -Infinity;
  for (const z of distances) {
    if (!Number.isFinite(z)) continue;
    near = Math.min(near, z);
    far = Math.max(far, z);
  }
  if (near === Infinity) return [0, 1];
  // Don't amplify rounding noise on a single front-facing plane.
  return far - near < 1e-4 ? [near, near + 1] : [near, far];
}

/** Linear camera-space depth. Black is background; the farthest surface remains at 24%. */
export function depthPixels(distances: Float32Array, range = visibleRange(distances)) {
  const [near, far] = range;
  if (!Number.isFinite(near) || !Number.isFinite(far) || near >= far) {
    throw new RangeError("Expected increasing finite depth bounds");
  }
  const rgba = new Uint8ClampedArray(distances.length * 4);
  for (let i = 0; i < distances.length; i++) {
    const z = distances[i];
    const t = Math.min(1, Math.max(0, (z - near) / (far - near)));
    const value = Number.isFinite(z) ? Math.round(255 - 194 * t) : 0;
    rgba[4 * i] = rgba[4 * i + 1] = rgba[4 * i + 2] = value;
    rgba[4 * i + 3] = 255;
  }
  return { rgba, range };
}
