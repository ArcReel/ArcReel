/** Labels 1–254 are one-based root indices. 0 is empty, 255 is an unbound occluder. */
export function maskPixels(labels: Uint8Array, offset: number) {
  const rgba = new Uint8ClampedArray(labels.length * 4);
  for (let i = 0; i < labels.length; i++) {
    const channel = labels[i] - 1 - offset;
    if (labels[i] !== 255 && channel >= 0 && channel < 3) rgba[4 * i + channel] = 255;
    rgba[4 * i + 3] = 255;
  }
  return rgba;
}
