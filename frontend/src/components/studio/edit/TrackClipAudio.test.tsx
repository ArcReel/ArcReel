import { render, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { TrackClipAudio } from "./TrackClipAudio";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it("shares one decode across clips, takes absolute stereo peaks and resamples the trimmed window on zoom", async () => {
  const fetchAudio = vi.fn(async () => new Response(new ArrayBuffer(1)));
  vi.stubGlobal("fetch", fetchAudio);
  const decode = vi.fn(async () => ({
    numberOfChannels: 2, sampleRate: 1000, length: 8,
    getChannelData: (channel: number) => channel
      ? [0, 0, 0, 0, 0, -.5, 0, 0]
      : [0, -.25, 0, 0, 0, 0, .1, 0],
  })).mockRejectedValueOnce(new Error("unsupported"));
  vi.stubGlobal("OfflineAudioContext", class { decodeAudioData = decode; });
  const { container, rerender } = render(<TrackClipAudio url="/broken" duration={1} width={6} fadeOut={.5} />);
  const paths = () => Array.from(container.querySelectorAll("path"), path => path.getAttribute("d"));
  await waitFor(() => expect(decode).toHaveBeenCalledOnce());
  expect(paths()).toEqual(["M0 10H6", "M6 0H3L6 20Z"]);
  rerender(<>
    <TrackClipAudio url="/music" duration={.004} width={6} />
    <TrackClipAudio url="/music" sourceIn={.004} duration={.004} width={6} />
  </>);
  await waitFor(() => expect(paths()).toEqual(["M1 5v10M4 9.5v1", "M1 0v20M4 8v4"]));
  rerender(<TrackClipAudio url="/music" sourceIn={.002} duration={.006} width={3} />);
  await waitFor(() => expect(paths()).toEqual(["M1 0v20"]));
  rerender(<TrackClipAudio url="/broken" duration={1} width={6} />);
  expect(fetchAudio).toHaveBeenCalledTimes(2);
  expect(decode).toHaveBeenCalledTimes(2);
  rerender(<TrackClipAudio duration={1} width={6} />);
  vi.spyOn(Date, "now").mockReturnValue(Date.now() + 15_000);
  rerender(<TrackClipAudio url="/broken" duration={.004} width={6} />);
  await waitFor(() => expect(paths()).toEqual(["M1 5v10M4 9.5v1"]));
});

it("keeps a quiet baseline without Web Audio or a source URL", () => {
  const { container, rerender } = render(<TrackClipAudio duration={1} width={9} />);
  const path = container.querySelector("path");
  expect(path).toHaveAttribute("d", "M0 10H9");
  rerender(<TrackClipAudio url="/missing" duration={1} width={9} />);
  expect(path).toHaveAttribute("d", "M0 10H9");
});

it("draws the entire fade on a 200ms sound", () => {
  const { container } = render(<TrackClipAudio duration={0.2} fadeOut={0.2} width={12} />);
  expect(container.querySelector('[data-fade="out"]')).toHaveAttribute("d", "M12 0H0L12 20Z");
});
