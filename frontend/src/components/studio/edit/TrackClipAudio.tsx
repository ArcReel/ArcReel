import { memo, useMemo } from "react";

/** Seconds in the scheduled (possibly truncated) placement, not the full source. */
export function fadeGeometry(duration: number, fadeIn: number, fadeOut: number) {
  const percent = (seconds: number) => duration > 0 ? Math.min(100, Math.max(0, seconds / duration * 100)) : 0;
  return { left: percent(fadeIn), right: percent(fadeOut) };
}

// A stable visual signature, not decoded sample amplitudes. Limit path complexity on long beds.
function waveform(seed: string, bars: number) {
  let state = 17;
  for (const char of seed) state = Math.imul(state ^ char.charCodeAt(0), 16777619);
  let path = "";
  for (let i = 0; i < bars; i++) {
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
    const h = 1 + Math.round((state / 2 ** 32) * (6 + 3 * Math.sin(i / 6)));
    path += `M${i * 3 + 1} ${10 - h}v${2 * h}`;
  }
  return path;
}

export const TrackClipAudio = memo(function TrackClipAudio({ seed, width, duration, fadeIn = 0, fadeOut = 0 }: {
  seed: string; width: number; duration: number; fadeIn?: number; fadeOut?: number;
}) {
  const bars = Math.max(1, Math.min(1800, Math.round(width / 3)));
  const path = useMemo(() => waveform(seed, bars), [seed, bars]);
  const { left, right } = fadeGeometry(duration, fadeIn, fadeOut);
  return (
    <svg aria-hidden className="pointer-events-none absolute inset-0 size-full" viewBox={`0 0 ${bars * 3} 20`} preserveAspectRatio="none">
      <path d={path} stroke="currentColor" strokeWidth="1.7" opacity=".6" />
      {left > 0 && <path data-fade="in" d={`M0 0H${bars * 3 * left / 100}L0 20Z`} fill="currentColor" opacity=".45" />}
      {right > 0 && <path data-fade="out" d={`M${bars * 3} 0H${bars * 3 * (1 - right / 100)}L${bars * 3} 20Z`} fill="currentColor" opacity=".45" />}
    </svg>
  );
});
