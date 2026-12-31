import { vi } from "vitest";
import { stubMediaElementPlayback } from "@/test/media-element";

export function stubPreviewPlayback() {
  const { play, pause } = stubMediaElementPlayback();
  const playing = new WeakSet<HTMLMediaElement>();
  play.mockImplementation(function (this: HTMLMediaElement) {
    playing.add(this);
    return Promise.resolve();
  });
  pause.mockImplementation(function (this: HTMLMediaElement) { playing.delete(this); });
  vi.spyOn(HTMLMediaElement.prototype, "paused", "get").mockImplementation(function (this: HTMLMediaElement) {
    return !playing.has(this);
  });
}
