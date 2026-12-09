import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { API } from "@/api";
import { useProjectsStore } from "@/stores/projects-store";
import type { EpisodeScript, ProjectData } from "@/types";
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

  it("renders the selected immutable video, explicit audio-off, subtitle track, and status", async () => {
    render(
      <PresentationPlayer projectName="demo" resourceType="videos" resourceId="E1S01" />,
    );

    const video = await screen.findByLabelText("分镜 2 成片预览");
    expect(video).toHaveAttribute(
      "src",
      "/api/v1/files/demo/versions/videos/E1S01_v3.mp4?v=sha256-v1%3Avideo",
    );
    expect(video).toHaveProperty("muted", true);
    await waitFor(() => expect(video).toHaveProperty("volume", 0));
    Object.defineProperty(video, "muted", { configurable: true, writable: true, value: false });
    Object.defineProperty(video, "volume", { configurable: true, writable: true, value: 0.5 });
    fireEvent.volumeChange(video);
    expect(video).toHaveProperty("muted", true);
    expect(video).toHaveProperty("volume", 0.5);
    expect(video.querySelector("track")).toHaveAttribute("kind", "captions");
    expect(screen.getByText("当前版本")).toBeInTheDocument();
    expect(screen.getByText("对应旧版内容")).toBeInTheDocument();
    expect(screen.getByText("机械字幕")).toBeInTheDocument();
    expect(API.getPresentation).toHaveBeenCalledWith(
      "demo",
      "videos",
      "E1S01",
      expect.objectContaining({ variant: "post_production" }),
    );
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

  it("reloads the shared model when the selected narration audio changes", async () => {
    render(
      <PresentationPlayer
        projectName="demo"
        resourceType="videos"
        resourceId="E1S01"
        initialVariant="use_tts"
      />,
    );
    await screen.findByLabelText("分镜 2 TTS 音轨");
    expect(API.getPresentation).toHaveBeenCalledTimes(1);

    act(() => {
      useProjectsStore.getState().updateAssetFingerprints({
        "audio/segment_E1S01.wav": 2,
      });
    });

    await waitFor(() => expect(API.getPresentation).toHaveBeenCalledTimes(2));
  });

  it("reloads the shared model when canonical project or script input refreshes", async () => {
    render(
      <PresentationPlayer projectName="demo" resourceType="videos" resourceId="E1S01" />,
    );
    await screen.findByLabelText("分镜 2 成片预览");
    expect(API.getPresentation).toHaveBeenCalledTimes(1);

    act(() => {
      useProjectsStore.getState().setCurrentProject("demo", { title: "Demo" } as ProjectData, {});
    });

    await waitFor(() => expect(API.getPresentation).toHaveBeenCalledTimes(2));
  });

  it("keeps TTS at unity when the provider track is explicitly disabled", async () => {
    vi.spyOn(API, "getPresentation").mockResolvedValue({
      ...tts,
      video: { ...tts.video, audio_enabled: false, gain: 0 },
    });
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
    expect(video).toHaveProperty("muted", true);
    expect(video).toHaveProperty("volume", 1);
    expect(audio).toHaveProperty("muted", false);
    expect(audio).toHaveProperty("volume", 1);

    Object.defineProperty(video, "muted", { configurable: true, writable: true, value: false });
    Object.defineProperty(video, "volume", { configurable: true, writable: true, value: 0.25 });
    fireEvent.volumeChange(video);
    expect(video).toHaveProperty("muted", true);
    expect(video).toHaveProperty("volume", 0.25);
    expect(audio).toHaveProperty("muted", false);
    expect(audio).toHaveProperty("volume", 0.25);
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

  it("keeps rendition recovery available when a TTS presentation cannot be built", async () => {
    vi.spyOn(API, "getPresentation").mockImplementation(async (_project, _type, _id, options) => {
      if (options?.variant === "use_tts") throw new Error("TTS unavailable");
      return post;
    });
    const user = userEvent.setup();
    render(
      <PresentationPlayer projectName="demo" resourceType="videos" resourceId="E1S01" />,
    );
    await screen.findByLabelText("分镜 2 成片预览");

    await user.click(screen.getByRole("button", { name: "TTS 叠加" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("TTS unavailable");
    await user.click(screen.getByRole("button", { name: "原音成片" }));

    expect(await screen.findByLabelText("分镜 2 成片预览")).toBeInTheDocument();
  });

  it("requests an explicit historical version without restoring it", async () => {
    useProjectsStore.setState({
      currentScripts: {
        "episode_1.json": {
          episode: 1,
          video_units: [{ unit_id: "E1U03" }, { unit_id: "E1U01" }],
        },
      } as unknown as Record<string, EpisodeScript>,
    });
    render(
      <PresentationPlayer
        projectName="demo"
        resourceType="reference_videos"
        resourceId="E1U01"
        videoVersion={7}
      />,
    );

    await screen.findByLabelText("视频单元 2 成片预览");
    expect(API.getPresentation).toHaveBeenCalledWith(
      "demo",
      "reference_videos",
      "E1U01",
      expect.objectContaining({ videoVersion: 7 }),
    );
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

  it("pauses active media before loading another rendition", async () => {
    const pause = vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => undefined);
    const user = userEvent.setup();
    render(
      <PresentationPlayer
        projectName="demo"
        resourceType="videos"
        resourceId="E1S01"
        initialVariant="use_tts"
      />,
    );
    await screen.findByLabelText("分镜 2 TTS 音轨");
    pause.mockClear();

    await user.click(screen.getByRole("button", { name: "原音成片" }));

    expect(pause).toHaveBeenCalledTimes(2);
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

  it("stops at the decoded media end and replays when the presentation is longer", async () => {
    const { video, pauseVideo, pauseAudio } = await renderNarratedPlayer();
    Object.defineProperty(video, "duration", { configurable: true, value: 5.98 });
    video.currentTime = 5.98;

    fireEvent.timeUpdate(video);

    expect(video.currentTime).toBe(5.98);
    expect(pauseVideo).toHaveBeenCalledOnce();
    expect(pauseAudio).toHaveBeenCalledOnce();

    fireEvent.play(video);

    expect(video.currentTime).toBe(0);
    expect(pauseVideo).toHaveBeenCalledOnce();
    expect(pauseAudio).toHaveBeenCalledOnce();
  });

  it("replays video and narration from the start when play is pressed at the boundary", async () => {
    const { video, audio, playNarration, pauseVideo } = await renderNarratedPlayer();
    video.currentTime = 6;
    audio.currentTime = 4.5;

    fireEvent.play(video);
    fireEvent.playing(video);

    expect(video.currentTime).toBe(0);
    expect(audio.currentTime).toBe(0);
    expect(playNarration).toHaveBeenCalled();
    expect(pauseVideo).not.toHaveBeenCalled();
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

  it("keeps resuming after buffering near the boundary instead of replaying", async () => {
    const { video } = await renderNarratedPlayer();
    video.currentTime = 5.9995;

    fireEvent.playing(video);

    expect(video.currentTime).toBe(5.9995);
  });

  it("suppresses the custom cue while native captions are showing", async () => {
    const nativeTrack = { mode: "hidden" };
    const textTracks = new EventTarget() as EventTarget & { length: number; 0: typeof nativeTrack };
    Object.defineProperties(textTracks, {
      length: { configurable: true, value: 1 },
      0: { configurable: true, value: nativeTrack },
    });
    let changeSubscriptions = 0;
    const addEventListener = textTracks.addEventListener.bind(textTracks);
    textTracks.addEventListener = (type, listener, options) => {
      if (type === "change") changeSubscriptions += 1;
      addEventListener(type, listener, options);
    };
    const createElement = document.createElement.bind(document);
    const createElementSpy = vi
      .spyOn(document, "createElement")
      .mockImplementation((tagName: string, options?: ElementCreationOptions) => {
        const element = createElement(tagName, options);
        if (element instanceof HTMLVideoElement) {
          Object.defineProperty(element, "textTracks", { configurable: true, get: () => textTracks });
        }
        return element;
      });
    try {
      render(
        <PresentationPlayer projectName="demo" resourceType="videos" resourceId="E1S01" />,
      );
      await screen.findByLabelText("分镜 2 成片预览");
      expect(screen.getByText("机械字幕")).toBeInTheDocument();
      await waitFor(() => expect(changeSubscriptions).toBeGreaterThan(0));

      nativeTrack.mode = "showing";
      act(() => textTracks.dispatchEvent(new Event("change")));

      await waitFor(() => expect(screen.queryByText("机械字幕")).not.toBeInTheDocument());
    } finally {
      createElementSpy.mockRestore();
    }
  });

  it("keeps custom subtitle clear of native controls, updates on paused seek, and hands off captions in video fullscreen", async () => {
    const multiCue: PresentationReadModel = {
      ...post,
      subtitles: [
        { start_microseconds: 0, duration_microseconds: 2_000_000, text: "第一行字幕\n第二行字幕", owner: "narrator", speaker: null },
        { start_microseconds: 2_000_000, duration_microseconds: 4_000_000, text: "拖动后的字幕", owner: "narrator", speaker: null },
      ],
    };
    vi.mocked(API.getPresentation).mockResolvedValue(multiCue);

    const nativeTrack = { kind: "captions", mode: "disabled" };
    const textTracks = new EventTarget() as EventTarget & { length: number; 0: typeof nativeTrack };
    Object.defineProperties(textTracks, {
      length: { configurable: true, value: 1 },
      0: { configurable: true, value: nativeTrack },
    });
    const createElement = document.createElement.bind(document);
    const createElementSpy = vi
      .spyOn(document, "createElement")
      .mockImplementation((tagName: string, options?: ElementCreationOptions) => {
        const element = createElement(tagName, options);
        if (element instanceof HTMLVideoElement) {
          Object.defineProperty(element, "textTracks", { configurable: true, get: () => textTracks });
        }
        return element;
      });
    const originalFullscreen = Object.getOwnPropertyDescriptor(document, "fullscreenElement");
    let fullscreenEl: Element | null = null;
    Object.defineProperty(document, "fullscreenElement", { configurable: true, get: () => fullscreenEl });

    try {
      render(<PresentationPlayer projectName="demo" resourceType="videos" resourceId="E1S01" />);
      const video = await screen.findByLabelText<HTMLVideoElement>("分镜 2 成片预览");
      const overlay = screen.getByTestId("presentation-subtitle-overlay");
      expect(overlay).toHaveTextContent("第一行字幕");
      expect(overlay).toHaveTextContent("第二行字幕");

      video.currentTime = 3;
      fireEvent.seeked(video);
      expect(screen.getByTestId("presentation-subtitle-overlay")).toHaveTextContent("拖动后的字幕");

      fullscreenEl = video;
      act(() => document.dispatchEvent(new Event("fullscreenchange")));
      expect(nativeTrack.mode).toBe("showing");
      await waitFor(() => expect(screen.queryByTestId("presentation-subtitle-overlay")).not.toBeInTheDocument());

      fullscreenEl = null;
      act(() => document.dispatchEvent(new Event("fullscreenchange")));
      expect(nativeTrack.mode).toBe("disabled");
      await waitFor(() => expect(screen.getByTestId("presentation-subtitle-overlay")).toHaveTextContent("拖动后的字幕"));
    } finally {
      createElementSpy.mockRestore();
      if (originalFullscreen) {
        Object.defineProperty(document, "fullscreenElement", originalFullscreen);
      } else {
        delete (document as { fullscreenElement?: Element | null }).fullscreenElement;
      }
    }
  });

  describe("startAt", () => {
    function renderAt(startAt: { seconds: number; requestId: string }, onStartApplied = vi.fn()) {
      const view = render(
        <PresentationPlayer
          projectName="demo"
          resourceType="videos"
          resourceId="E1S01"
          startAt={startAt}
          onStartApplied={onStartApplied}
        />,
      );
      return { ...view, onStartApplied };
    }

    // findBy* 在 video 挂载后即返回，此时 startAt 的 passive effect 可能尚未挂上 loadedmetadata 监听；
    // 先冲刷 effect，再触发事件，避免事件先于监听而丢失。
    async function findVideoReady() {
      const video = await screen.findByLabelText("分镜 2 成片预览");
      await act(async () => {});
      return video;
    }

    it("元数据到达后定位到起始时间并开始播放", async () => {
      const play = vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
      const { onStartApplied } = renderAt({ seconds: 2.5, requestId: "r1" });
      const video = await findVideoReady();
      expect(play).not.toHaveBeenCalled();

      fireEvent.loadedMetadata(video);

      expect(video).toHaveProperty("currentTime", 2.5);
      expect(play).toHaveBeenCalledTimes(1);
      expect(onStartApplied).toHaveBeenCalledWith("r1");
    });

    it("超出可播放范围时夹到范围内", async () => {
      vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
      renderAt({ seconds: 99, requestId: "r1" });
      const video = await findVideoReady();

      fireEvent.loadedMetadata(video);

      expect(video).toHaveProperty("currentTime", 5.95);
    });

    it("leaves room to play before the decoded media end", async () => {
      vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
      renderAt({ seconds: 6, requestId: "r1" });
      const video = await findVideoReady();
      Object.defineProperty(video, "duration", { configurable: true, value: 5.8 });

      fireEvent.loadedMetadata(video);
      fireEvent.play(video);

      expect(video).toHaveProperty("currentTime", 5.75);
    });

    it("浏览器拦截自动播放时停在起始位置，不抛错", async () => {
      vi.spyOn(HTMLMediaElement.prototype, "play").mockRejectedValue(new DOMException("blocked", "NotAllowedError"));
      renderAt({ seconds: 1, requestId: "r1" });
      const video = await findVideoReady();

      fireEvent.loadedMetadata(video);

      expect(video).toHaveProperty("currentTime", 1);
    });

    it("同一个请求只生效一次，换请求再定位一次", async () => {
      const play = vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
      const onStartApplied = vi.fn();
      const view = renderAt({ seconds: 2, requestId: "r1" }, onStartApplied);
      const video = await findVideoReady();
      fireEvent.loadedMetadata(video);
      expect(play).toHaveBeenCalledTimes(1);

      Object.defineProperty(video, "readyState", { configurable: true, value: HTMLMediaElement.HAVE_METADATA });
      view.rerender(
        <PresentationPlayer
          projectName="demo"
          resourceType="videos"
          resourceId="E1S01"
          startAt={{ seconds: 2, requestId: "r1" }}
          onStartApplied={onStartApplied}
        />,
      );
      expect(play).toHaveBeenCalledTimes(1);

      view.rerender(
        <PresentationPlayer
          projectName="demo"
          resourceType="videos"
          resourceId="E1S01"
          startAt={{ seconds: 4, requestId: "r2" }}
          onStartApplied={onStartApplied}
        />,
      );
      expect(video).toHaveProperty("currentTime", 4);
      expect(play).toHaveBeenCalledTimes(2);
      expect(onStartApplied).toHaveBeenLastCalledWith("r2");
    });

    it("没有 startAt 时不自动播放", async () => {
      const play = vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
      render(<PresentationPlayer projectName="demo" resourceType="videos" resourceId="E1S01" />);
      const video = await findVideoReady();
      fireEvent.loadedMetadata(video);
      expect(play).not.toHaveBeenCalled();
    });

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
