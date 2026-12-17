import { memo, useEffect, useMemo, useState } from "react";
import { audioPeaks, waveform } from "./audio-peaks";

/** Seconds in the scheduled (possibly truncated) placement, not the full source. */
export function fadeGeometry(duration: number, fadeIn: number, fadeOut: number) {
  const percent = (seconds: number) => duration > 0 ? Math.min(100, Math.max(0, seconds / duration * 100)) : 0;
  return { left: percent(fadeIn), right: percent(fadeOut) };
}

export const TrackClipAudio = memo(function TrackClipAudio({ url, sourceIn = 0, width, duration, fadeIn = 0, fadeOut = 0 }: {
  url?: string; sourceIn?: number; width: number; duration: number; fadeIn?: number; fadeOut?: number;
}) {
  const bars = Math.max(1, Math.min(1800, Math.round(width / 3)));
  const [audio, setAudio] = useState<{ url: string; data: Awaited<ReturnType<typeof audioPeaks>> }>();
  useEffect(() => {
    if (!url || typeof OfflineAudioContext === "undefined") return;
    let active = true;
    void audioPeaks(url).then(data => { if (active) setAudio({ url, data }); });
    return () => { active = false; };
  }, [url]);
  const data = audio && audio.url === url ? audio.data : undefined;
  const path = useMemo(() => data ? waveform(data, sourceIn, duration, bars) : `M0 10H${bars * 3}`,
    [data, sourceIn, duration, bars]);
  const { left, right } = fadeGeometry(duration, fadeIn, fadeOut);
  return (
    <svg aria-hidden className="pointer-events-none absolute inset-0 size-full" viewBox={`0 0 ${bars * 3} 20`} preserveAspectRatio="none">
      <path d={path} stroke="currentColor" strokeWidth="1.7" opacity={data ? .6 : .25} />
      {left > 0 && <path data-fade="in" d={`M0 0H${bars * 3 * left / 100}L0 20Z`} fill="currentColor" opacity=".45" />}
      {right > 0 && <path data-fade="out" d={`M${bars * 3} 0H${bars * 3 * (1 - right / 100)}L${bars * 3} 20Z`} fill="currentColor" opacity=".45" />}
    </svg>
  );
});
