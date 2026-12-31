import { safeLocalStorageGet, safeLocalStorageSet } from "@/utils/storage";

export const PLAYBACK_RATES = [0.5, 0.75, 1, 1.25, 1.5, 2] as const;
export type PlaybackRate = (typeof PLAYBACK_RATES)[number];

const STORAGE_KEY = "arcreel.edit.playbackRate";

export function readPlaybackRate(): PlaybackRate {
  const saved = safeLocalStorageGet(STORAGE_KEY);
  return PLAYBACK_RATES.find(rate => String(rate) === saved) ?? 1;
}

export function savePlaybackRate(rate: PlaybackRate) {
  safeLocalStorageSet(STORAGE_KEY, String(rate));
}
