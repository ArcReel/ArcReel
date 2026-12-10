import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { API } from "@/api";
import { useProjectsStore } from "@/stores/projects-store";
import type { EpisodeScript } from "@/types";
import type { PresentationReadModel } from "@/types/generation/presentation";
import { PresentationPlayer } from "./PresentationPlayer";

const post: PresentationReadModel = {
  schema_version: 1,
  provenance: "verified",
  episode: 1,
  resource_type: "videos",
  script_file: "episode_1.json",
  subtitle_artifact_path: "subtitles/post.json",
  presentation_artifact_path: "presentations/post.json",
  persisted: true,
  unit_id: "E1S01",
  variant: "post_production",
  speech_mode: "narrator_voiceover",
  selection: "current",
  currency: "stale",
  video: {
    artifact_path: "versions/videos/E1S01_v3.mp4",
    version: 3,
    selection: "current",
    currency: "stale",
    basis: { kind: "artifact-components/video", kind_version: 1, digest: "sha256-v1:v" },
    content_digest: "sha256-v1:video",
    actual_duration_seconds: 6,
    start_microseconds: 0,
    duration_microseconds: 6_000_000,
    audio_enabled: false,
    gain: 0,
  },
  narration_audio: null,
  subtitles: [
    { start_microseconds: 0, duration_microseconds: 6_000_000, text: "机械字幕", owner: "narrator", speaker: null },
  ],
  subtitle_basis: { kind: "artifact-speech/mechanical-subtitle", kind_version: 1, digest: "sha256-v1:s" },
  presentation_basis: { kind: "artifact-speech/presentation", kind_version: 1, digest: "sha256-v1:p" },
  timing: "mechanical",
  subtitles_adjustable: true,
  subtitles_webvtt: "WEBVTT\n\n1\n00:00:00.000 --> 00:00:06.000\n机械字幕\n",
};

const tts: PresentationReadModel = {
  ...post,
  variant: "use_tts",
  currency: "current",
  video: { ...post.video, currency: "current", audio_enabled: true, gain: 1 },
  narration_audio: {
    artifact_path: "versions/audio/E1S01_v2.wav",
    version: 2,
    selection: "current",
    currency: "current",
    basis: { kind: "narration-delivery/tts-audio", kind_version: 1, digest: "sha256-v1:a" },
    content_digest: "sha256-v1:audio",
    actual_duration_seconds: 4.5,
    start_microseconds: 0,
    duration_microseconds: 4_500_000,
    gain: 1,
  },
};

const narrationScripts = {
  "episode_1.json": {
    episode: 1,
    segments: [{ segment_id: "E1S07" }, { segment_id: "E1S01" }, { segment_id: "E1S02" }],
  },
} as unknown as Record<string, EpisodeScript>;

describe("PresentationPlayer", () => {
  beforeEach(() => {
    useProjectsStore.setState({
      assetFingerprints: {},
      projectSnapshotRevisions: {},
      currentScripts: narrationScripts,
    });
    vi.spyOn(API, "getPresentation").mockImplementation(async (_project, _type, _id, options) =>
      options?.variant === "use_tts" ? tts : post,
    );
    vi.spyOn(API, "downloadPresentationBundle").mockResolvedValue({
      blob: new Blob(["zip"]),
      filename: "presentation.zip",
    });
    globalThis.URL.createObjectURL = vi.fn(() => "blob:presentation");
    globalThis.URL.revokeObjectURL = vi.fn();
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
  });

  it("switches to TTS, synchronizes its unity track, and pins bundle versions", async () => {
    const play = vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
    const user = userEvent.setup();
    render(
      <PresentationPlayer projectName="demo" resourceType="videos" resourceId="E1S01" />,
    );
    await screen.findByLabelText("分镜 2 成片预览");

    await user.click(screen.getByRole("button", { name: "TTS 叠加" }));
    const video = await screen.findByLabelText("分镜 2 成片预览");
    const audio = await screen.findByLabelText("分镜 2 TTS 音轨");
    expect(screen.getByText("当前版本")).toBeInTheDocument();
    expect(screen.getByText("与当前内容一致")).toBeInTheDocument();
    expect(video).toHaveProperty("muted", false);
    expect(audio).toHaveAttribute(
      "src",
      "/api/v1/files/demo/versions/audio/E1S01_v2.wav?v=sha256-v1%3Aaudio",
    );
    fireEvent.play(video);
    await waitFor(() => expect(play).toHaveBeenCalled());

    Object.defineProperty(video, "volume", { configurable: true, writable: true, value: 0.4 });
    Object.defineProperty(video, "muted", { configurable: true, writable: true, value: true });
    Object.defineProperty(video, "playbackRate", { configurable: true, writable: true, value: 1.5 });
    fireEvent.volumeChange(video);
    fireEvent.rateChange(video);
    expect(audio).toHaveProperty("volume", 0.4);
    expect(audio).toHaveProperty("muted", true);
    expect(audio).toHaveProperty("playbackRate", 1.5);

    await user.click(screen.getByRole("button", { name: "下载可编辑包" }));
    expect(API.downloadPresentationBundle).toHaveBeenCalledWith(
      "demo",
      "videos",
      "E1S01",
      expect.objectContaining({ variant: "use_tts", videoVersion: 3, audioVersion: 2 }),
    );
  });

  it("pauses TTS while video buffers and resynchronizes when playback resumes", async () => {
    const play = vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
    const pause = vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => undefined);
    render(
      <PresentationPlayer
        projectName="demo"
        resourceType="videos"
        resourceId="E1S01"
        initialVariant="use_tts"
      />,
    );

    const video = await screen.findByLabelText("分镜 2 成片预览");
    const audio = await screen.findByLabelText("分镜 2 TTS 音轨");
    Object.defineProperty(video, "currentTime", { configurable: true, writable: true, value: 2 });
    Object.defineProperty(audio, "currentTime", { configurable: true, writable: true, value: 0 });

    play.mockClear();
    pause.mockClear();
    fireEvent.waiting(video);
    expect(pause).toHaveBeenCalledTimes(1);

    fireEvent.playing(video);
    expect(audio).toHaveProperty("currentTime", 2);
    await waitFor(() => expect(play).toHaveBeenCalledTimes(1));

    pause.mockClear();
    fireEvent.stalled(video);
    expect(pause).toHaveBeenCalledTimes(1);
  });

  it("discards a late response after the requested unit changes", async () => {
    let resolveFirst: ((value: PresentationReadModel) => void) | undefined;
    let resolveSecond: ((value: PresentationReadModel) => void) | undefined;
    vi.spyOn(API, "getPresentation").mockImplementation(
      (_project, _type, id) =>
        new Promise<PresentationReadModel>((resolve) => {
          if (id === "E1S01") resolveFirst = resolve;
          else resolveSecond = resolve;
        }),
    );
    const { rerender } = render(
      <PresentationPlayer projectName="demo" resourceType="videos" resourceId="E1S01" />,
    );

    rerender(
      <PresentationPlayer projectName="demo" resourceType="videos" resourceId="E1S02" />,
    );
    resolveSecond?.({
      ...post,
      unit_id: "E1S02",
      video: { ...post.video, artifact_path: "versions/videos/E1S02_v1.mp4" },
    });
    const secondUrl = "/api/v1/files/demo/versions/videos/E1S02_v1.mp4?v=sha256-v1%3Avideo";
    expect(await screen.findByLabelText("分镜 3 成片预览")).toHaveAttribute("src", secondUrl);

    resolveFirst?.(post);
    await waitFor(() => {
      expect(screen.getByLabelText("分镜 3 成片预览")).toHaveAttribute("src", secondUrl);
    });
    expect(screen.queryByLabelText("分镜 2 成片预览")).not.toBeInTheDocument();
  });

  async function renderNarratedPlayer() {
    render(
      <PresentationPlayer
        projectName="demo"
        resourceType="videos"
        resourceId="E1S01"
        initialVariant="use_tts"
      />,
    );
    const video = await screen.findByLabelText<HTMLVideoElement>("分镜 2 成片预览");
    const audio = await screen.findByLabelText<HTMLAudioElement>("分镜 2 TTS 音轨");
    const pauseVideo = vi.spyOn(video, "pause").mockImplementation(() => undefined);
    const pauseAudio = vi.spyOn(audio, "pause").mockImplementation(() => undefined);
    const playNarration = vi.spyOn(audio, "play").mockResolvedValue();
    return { video, audio, pauseVideo, pauseAudio, playNarration };
  }

  it("stops browser playback at the modeled video-stream boundary", async () => {
    const { video, pauseVideo, pauseAudio } = await renderNarratedPlayer();
    video.currentTime = 6.2;

    fireEvent.timeUpdate(video);

    expect(video.currentTime).toBe(6);
    expect(pauseVideo).toHaveBeenCalled();
    expect(pauseAudio).toHaveBeenCalled();
  });

  it("replays from the nonzero presentation start after the browser resets ended media", async () => {
    vi.mocked(API.getPresentation).mockResolvedValue({
      ...tts,
      video: { ...tts.video, start_microseconds: 2_000_000 },
    });
    const { video } = await renderNarratedPlayer();
    Object.defineProperty(video, "duration", { configurable: true, value: 6 });
    video.currentTime = video.duration;
    fireEvent.ended(video);

    video.currentTime = 0;
    fireEvent.play(video);

    expect(video.currentTime).toBe(2);
  });

  describe("startAt", () => {

    // findBy* 在 video 挂载后即返回，此时 startAt 的 passive effect 可能尚未挂上 loadedmetadata 监听；
    // 先冲刷 effect，再触发事件，避免事件先于监听而丢失。
    async function findVideoReady() {
      const video = await screen.findByLabelText("分镜 2 成片预览");
      await act(async () => {});
      return video;
    }

    it("suppresses expected narration autoplay rejections and warns unexpected errors once per source", async () => {
      const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});
      const debugSpy = vi.spyOn(console, "debug").mockImplementation(() => {});
      const playSpy = vi
        .spyOn(HTMLMediaElement.prototype, "play")
        .mockRejectedValue(new DOMException("blocked", "NotAllowedError"));

      render(
        <PresentationPlayer
          projectName="demo"
          resourceType="videos"
          resourceId="E1S01"
          initialVariant="use_tts"
        />,
      );
      const video = await findVideoReady();
      Object.defineProperty(video, "paused", { configurable: true, value: false });
      Object.defineProperty(video, "currentTime", { configurable: true, writable: true, value: 1 });

      fireEvent.timeUpdate(video);
      fireEvent.timeUpdate(video);
      await waitFor(() => expect(playSpy).toHaveBeenCalledTimes(2));
      expect(warnSpy).not.toHaveBeenCalled();
      expect(debugSpy).not.toHaveBeenCalled();

      playSpy.mockRejectedValue(new DOMException("decode failure", "NotSupportedError"));
      fireEvent.timeUpdate(video);
      fireEvent.timeUpdate(video);
      await waitFor(() => expect(playSpy).toHaveBeenCalledTimes(4));
      expect(warnSpy).toHaveBeenCalledTimes(1);
    });
  });
});
