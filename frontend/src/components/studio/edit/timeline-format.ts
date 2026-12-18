import type { EditClip } from "@/types/edit-timeline";

export function timecode(seconds: number): string {
  const ms = Math.round(seconds * 1000);
  const rest = (ms % 60000) / 1000;
  return Math.floor(ms / 60000) + ":" + (rest < 10 ? "0" : "") + rest;
}

export function clipLabel(clip: EditClip, index?: number): string {
  const shot = clip.name || clip.material_id || clip.unit_id?.trim() || (index !== undefined ? `#${index + 1}` : "");
  return [shot, timecode(clip.start)].filter(Boolean).join(" · ");
}

/** 剪辑界面的时间读数与片段身份色。读数用秒，最多两位小数。 */
export function formatClock(seconds: number): string {
  const tenths = Math.round(Math.max(0, seconds) * 10);
  const minutes = Math.floor(tenths / 600);
  const rest = (tenths % 600) / 10;
  return `${String(minutes).padStart(2, "0")}:${rest.toFixed(1).padStart(4, "0")}`;
}

export function formatSeconds(seconds: number): string {
  return String(Number(seconds.toFixed(2)));
}

export function rulerStep(duration: number): number {
  const steps = [1, 2, 5, 10, 15, 30, 60, 120, 300];
  return steps.find((step) => duration / step <= 12) ?? 600;
}

export function unitHue(unitId: string): number {
  let hash = 0;
  for (const char of unitId) hash = (hash * 31 + char.charCodeAt(0)) % 360;
  return (hash * 67 + 210) % 360;
}
