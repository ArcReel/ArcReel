import { Profiler } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { API } from "@/api";
import { useProjectsStore } from "@/stores/projects-store";
import * as episode from "../shots/episode-shots";
import type { EditTimelinePreviewMedia, EditTimelineReadout, EditTimelineSummary } from "@/types/edit-timeline";
import { parseStudioLocation } from "../studio-location";
import { StudioContext, type StudioContextValue } from "../studio-context";
import { EditInspector } from "./EditInspector";
import { EditTracks } from "./EditTracks";
import { EditSessionProvider, useEditSession, type EditView } from "./edit-session";
import { usePreviewPlayer } from "./usePreviewPlayer";

afterEach(() => vi.restoreAllMocks());

function Tracks() {
  const { view } = useEditSession();
  return view && <ReadyTracks view={view} />;
}

function ReadyTracks({ view }: { view: EditView }) {
  const player = usePreviewPlayer(view.media, () => null, [], () => null);
  return <EditTracks view={view} player={player} />;
}

async function renderTracks(duration = 2, materials = false) {
  const timeline = { id: "tl-1", name: "初剪", episode: 1 };
  const location = { project: "demo", episode: 1, stage: "edit", selection: { kind: "clip", timeline_id: timeline.id, clip_id: "c1" } };
  vi.spyOn(API, "listEditTimelines").mockResolvedValue({ timelines: [{ ...timeline, revision: 1 } as EditTimelineSummary] });
  vi.spyOn(API, "getEditTimeline").mockResolvedValue({
    timeline, schema_version: 3, revision: 1, latest_revision: 1, duration, audio_clips: materials ? (["music", "sfx", "ambience", "voiceover"] as const).map((role, lane) => ({
      role, lane, id: "a" + (lane + 1), material_id: "sound", name: "Rain", status: "ready", content_version_id: "v1",
      start: 0, end: 0.2, source_in: 0, source_out: 0.2, volume: 1, fade_in: 0, fade_out: 0, source_duration: 1,
    })) : [], issues: [],
    clips: [{
      id: "c1", start: 0, duration,
      ...(materials ? { source_kind: "material" as const, unit_id: null, status: "ready" as const, name: "E1S01", media_type: "image" as const,
        material_id: "photo", content_version_id: "v1" } : { source_kind: "shot" as const, unit_id: "E1S01", status: "video_missing" as const }),
      video_version: null, source_duration: null, trim: materials ? { source_in: 0, source_out: duration, basis_version: null } : null, source_volume: 1, hold: 0,
      carries_narration: false, narration: null, reason: null, transition_to_next: null,
    }],
  });
  vi.spyOn(API, "getEditTimelinePreviewMedia").mockResolvedValue({
    timeline_id: timeline.id, revision: 1, narration: "without_narration",
    schedule: { duration_us: duration * 1e6, clips: [], narrations: [], subtitles: [], audio_clips: [] },
  });
  render(
    <StudioContext.Provider value={{ location } as StudioContextValue}>
      <EditSessionProvider episode={1}><Tracks /><EditInspector /></EditSessionProvider>
    </StudioContext.Provider>,
  );
  return screen.findByRole("button", { name: /^片段 E1S01/ });
}

it.each([2, 30])("自动缩放为 %i 秒的时间线预留一秒，画布不超出标签列后的可见宽度", async (duration) => {
  vi.spyOn(Element.prototype, "clientWidth", "get").mockReturnValue(1601);
  vi.spyOn(HTMLElement.prototype, "offsetLeft", "get").mockReturnValue(90);
  const clip = await renderTracks(duration);
  const canvas = clip.closest<HTMLElement>("[style*='--tracks-w']")!;
  expect(screen.getByTestId("edit-zoom")).toHaveValue(duration === 2 ? "4" : "2");
  expect(parseFloat(canvas.style.getPropertyValue("--tracks-w"))).toBeLessThanOrEqual(1511);
});

it("点击片段不提示未提交，横向拖动达到 4px 才进入试排", async () => {
  const clip = await renderTracks();
  clip.setPointerCapture = vi.fn();
  const warning = () => screen.queryByText("剪辑改动尚未提交");

  fireEvent.pointerDown(clip, { pointerId: 1, button: 0, clientX: 100 });
  expect(warning()).toBeNull();
  fireEvent.pointerMove(clip, { pointerId: 1, clientX: 103 });
  expect(warning()).toBeNull();
  fireEvent.pointerUp(clip, { pointerId: 1, clientX: 103 });
  expect(warning()).toBeNull();

  fireEvent.pointerDown(clip, { pointerId: 2, button: 0, clientX: 100 });
  fireEvent.pointerMove(clip, { pointerId: 2, clientX: 96 });
  expect(warning()).toBeVisible();
  fireEvent.pointerUp(clip, { pointerId: 2, clientX: 96 });
  expect(warning()).toBeNull();
});

it("同一时刻的四段音频分轨显示，静图只调整时长", async () => {
  await renderTracks(3, true);
  for (const [index, role] of ["配乐", "音效", "环境音", "外部配音"].entries()) {
    expect(screen.getByRole("button", { name: new RegExp(role + " · Rain") })).toHaveAttribute("data-lane", String(index));
  }
  expect(screen.getByLabelText("静图时长")).toBeVisible();
  expect(screen.queryByLabelText("入点")).not.toBeInTheDocument();
});

it("触摸滑过轨道和片段保留原播放位置，拖动标尺和鼠标点击轨道仍可定位", async () => {
  const clip = await renderTracks();
  const ruler = screen.getByTestId("edit-ruler");
  const canvas = clip.closest<HTMLElement>("[style*='--tracks-w']")!;
  canvas.setPointerCapture = vi.fn();
  clip.setPointerCapture = vi.fn();
  const head = screen.getByTestId("edit-playhead");
  const drag = (target: HTMLElement, pointerType: string, clientX: number) => {
    const pointer = { pointerType, pointerId: 1, button: 0, clientX };
    fireEvent.pointerDown(target, pointer);
    fireEvent.pointerMove(target, { ...pointer, clientX: clientX + 10 });
    fireEvent.pointerUp(target, { ...pointer, clientX: clientX + 10 });
    fireEvent.lostPointerCapture(target, pointer);
  };
  const start = head.style.transform;
  drag(ruler, "touch", 25);
  const scrubbed = head.style.transform;
  expect(scrubbed).not.toBe(start);
  drag(canvas, "touch", 50);
  expect(head).toHaveStyle({transform:scrubbed});
  drag(clip, "touch", 15);
  expect(head).toHaveStyle({transform:scrubbed});
  drag(canvas, "mouse", 50);
  expect(head).not.toHaveStyle({transform:scrubbed});
});

it("脚本未变时轨道缩略图跟随同路径的指纹更新", async () => {
  const path = "thumbnails/clip.png";
  const previous = useProjectsStore.getState().assetFingerprints;
  vi.spyOn(episode, "useEpisodeScript").mockReturnValue({
    kind: "segments", file: "episode.json", revision: 1, status: "ready",
    shots: [episode.shotFacts({ segment_id: "E1S01", generated_assets: { video_thumbnail: path } }, "segments")],
  });
  try {
    useProjectsStore.getState().updateAssetFingerprints({ [path]: 1 });
    await renderTracks();
    const tile = () => screen.getByRole("button", { name: /^片段 E1S01/ })
      .querySelector<HTMLElement>(".edit-strip")?.style.getPropertyValue("--tile");
    expect(tile()).toContain("clip.png?v=1");
    await act(async () => { useProjectsStore.getState().updateAssetFingerprints({ [path]: 2 }); });
    await waitFor(() => expect(tile()).toContain("clip.png?v=2"));
  } finally {
    act(() => useProjectsStore.setState({ assetFingerprints: previous }));
  }
});

function buildLargeTimeline(clipCount = 250) {
  const timeline = { id: "tl-large", name: "长片剪辑", episode: 1 };
  const clips: EditTimelineReadout["clips"] = [];
  const scheduleClips: EditTimelinePreviewMedia["schedule"]["clips"] = [];
  const narrations: EditTimelinePreviewMedia["schedule"]["narrations"] = [];
  const subtitles: EditTimelinePreviewMedia["schedule"]["subtitles"] = [];
  let t = 0;
  for (let i = 1; i <= clipCount; i++) {
    const dur = 4;
    const id = `c${i}`;
    const unitId = `E1S${String(i).padStart(3, "0")}`;
    clips.push({
      id,
      start: t,
      duration: dur,
      source_kind: "shot",
      unit_id: unitId,
      status: "ready",
      video_version: 1,
      source_duration: dur + 2,
      trim: { source_in: 0, source_out: dur, basis_version: 1 },
      source_volume: 1,
      hold: 0,
      carries_narration: true,
      narration: { start: 0, end: dur - 0.2 },
      reason: null,
      transition_to_next: i % 5 === 0 ? { type: "dissolve", duration: 0.5 } : null,
      subtitles: [
        { index: 0, source: `旁白 ${i}A`, text: `旁白 ${i}A` },
        { index: 1, source: `旁白 ${i}B`, text: `旁白 ${i}B` },
      ],
    });
    scheduleClips.push({
      clip_id: id,
      unit_id: unitId,
      video_path: `videos/${unitId}.mp4`,
      video_version: 1,
      content_version_id: `v1-${i}`,
      is_image: false,
      media_duration_us: (dur + 2) * 1e6,
      missing_us: 0,
      start_us: t * 1e6,
      source_in_us: 0,
      source_duration_us: dur * 1e6,
      volume: 1,
      hold_us: 0,
      fade_in_us: 0,
      fade_out_us: 0,
      transition_to_next: i % 5 === 0 ? { type: "dissolve", duration_us: 500000 } : null,
    });
    narrations.push({
      clip_id: id,
      start_us: t * 1e6,
      duration_us: (dur - 0.2) * 1e6,
      audio_path: `nar/${unitId}.wav`,
    });
    subtitles.push(
      { clip_id: id, sentence: 0, text: `旁白 ${i}A`, start_us: t * 1e6, duration_us: 1.5e6 },
      { clip_id: id, sentence: 1, text: `旁白 ${i}B`, start_us: (t + 2) * 1e6, duration_us: 1.5e6 },
    );
    t += dur;
  }
  const audioClips: EditTimelineReadout["audio_clips"] = Array.from({ length: 20 }, (_, i) => {
    const start = i * 50;
    return {
      id: `a${i + 1}`,
      material_id: `mat-${i + 1}`,
      content_version_id: `av-${i + 1}`,
      role: i % 2 === 0 ? "music" : "sfx",
      lane: i % 2,
      status: "ready",
      name: `BGM ${i + 1}`,
      source_duration: 60,
      start,
      end: start + 20,
      source_in: 0,
      source_out: 20,
      volume: 0.7,
      fade_in: 0.5,
      fade_out: 0.5,
    };
  });
  const readout: EditTimelineReadout = {
    timeline,
    schema_version: 3,
    revision: 1,
    latest_revision: 1,
    duration: t,
    clips,
    audio_clips: audioClips,
    issues: [],
  };
  const media: EditTimelinePreviewMedia = {
    timeline_id: timeline.id,
    revision: 1,
    narration: "with_narration",
    schedule: {
      duration_us: t * 1e6,
      clips: scheduleClips,
      narrations,
      subtitles,
      audio_clips: audioClips.map((a) => ({
        clip_id: a.id,
        material_id: a.material_id,
        role: a.role,
        start_us: a.start * 1e6,
        duration_us: 20e6,
        audio_path: `materials/${a.id}.mp3`,
        source_in_us: 0,
        volume: 0.7,
        fade_in_us: 500000,
        fade_out_us: 500000,
      })),
    },
  };
  return { timeline, readout, media };
}

function renderLargeTimeline({
  onTracksRender,
  onPlayerReady,
}: {
  onTracksRender?: () => void;
  onPlayerReady?: (player: ReturnType<typeof usePreviewPlayer>) => void;
} = {}) {
  const fixture = buildLargeTimeline(250);
  vi.spyOn(Element.prototype, "clientWidth", "get").mockReturnValue(1200);
  vi.spyOn(HTMLElement.prototype, "offsetLeft", "get").mockReturnValue(96);
  vi.spyOn(API, "listEditTimelines").mockResolvedValue({
    timelines: [{ ...fixture.timeline, revision: 1, updated_at: "2026-12-25T00:00:00Z" } as EditTimelineSummary],
  });
  vi.spyOn(API, "getEditTimeline").mockResolvedValue(fixture.readout);
  vi.spyOn(API, "getEditTimelinePreviewMedia").mockResolvedValue(fixture.media);

  let currentLocation = parseStudioLocation("/app/studio/demo/episodes/1/edit", `?tl=${fixture.timeline.id}&clip=c1`)!;
  let rerenderApp: () => void = () => {};
  const go: StudioContextValue["go"] = (next) => {
    currentLocation = next;
    rerenderApp();
  };

  function Harness() {
    const { view, exportRevision } = useEditSession();
    const player = usePreviewPlayer(view?.media ?? null, () => null, [], () => null);
    onPlayerReady?.(player);
    if (!view) return null;
    return (
      <>
        <span data-testid="export-rev">{exportRevision ?? "none"}</span>
        <Profiler id="large-edit-tracks" onRender={() => { onTracksRender?.(); }}>
          <EditTracks view={view} player={player} />
        </Profiler>
      </>
    );
  }

  const ui = () => (
    <StudioContext.Provider value={{ location: currentLocation, go } as StudioContextValue}>
      <EditSessionProvider episode={1}>
        <Harness />
        <EditInspector />
      </EditSessionProvider>
    </StudioContext.Provider>
  );
  const rendered = render(ui());
  rerenderApp = () => rendered.rerender(ui());
  return { ...rendered, fixture };
}

it("250 片段时间线按横向视窗裁剪各轨 DOM，滚屏时按需挂载并始终固定选中片段", async () => {
  renderLargeTimeline();
  const scroller = await screen.findByTestId("edit-tracks");
  await screen.findByRole("button", { name: /^片段 E1S001/ });

  const initialClips = scroller.querySelectorAll("[data-clip-id]").length;
  const initialCuts = scroller.querySelectorAll(".edit-cut").length;
  expect(initialClips).toBeGreaterThan(10);
  expect(initialClips).toBeLessThan(60);
  expect(initialCuts).toBeLessThan(60);
  // 未打开任何转场弹层时不预挂载 249 个 Popover 内容节点
  expect(document.querySelectorAll('[data-slot="popover-content"]')).toHaveLength(0);
  expect(scroller.querySelector('[data-clip-id="c200"]')).toBeNull();

  // 横向滚动到中段（约 4000px / 12pps ≈ 333s，对应 c80..c95 附近）
  scroller.scrollLeft = 4000;
  fireEvent.scroll(scroller);

  expect(scroller.querySelector('[data-clip-id="c85"]')).not.toBeNull();
  // 当前选中片段 c1 仍固定保留在 DOM 中，保证键盘操作与焦点不丢失
  expect(scroller.querySelector('[data-clip-id="c1"]')).not.toBeNull();
  expect(scroller.querySelectorAll("[data-clip-id]").length).toBeLessThan(70);
});

it("共享单个转场弹层：点切点只打开一个 Popover，支持选择提交与再次点击关闭", async () => {
  const editSpy = vi.spyOn(API, "editTimeline").mockResolvedValue({ revision: 2 } as never);
  renderLargeTimeline();
  const scroller = await screen.findByTestId("edit-tracks");
  await screen.findByRole("button", { name: /^片段 E1S001/ });

  const firstCut = scroller.querySelector<HTMLButtonElement>('[data-cut-clip-id="c1"]')!;
  expect(firstCut).toBeTruthy();
  expect(document.querySelectorAll('[data-slot="popover-content"]')).toHaveLength(0);

  fireEvent.click(firstCut);
  expect(document.querySelectorAll('[data-slot="popover-content"]')).toHaveLength(1);
  expect(firstCut).toHaveAttribute("aria-expanded", "true");

  // 再次点击同一切点按钮应关闭弹层
  fireEvent.click(firstCut);
  expect(document.querySelectorAll('[data-slot="popover-content"]')).toHaveLength(0);
  expect(firstCut).toHaveAttribute("aria-expanded", "false");

  // 重新打开并选择“叠化”提交转场操作
  fireEvent.click(firstCut);
  fireEvent.click(screen.getByRole("button", { name: "叠化" }));
  expect(document.querySelectorAll('[data-slot="popover-content"]')).toHaveLength(0);
  expect(editSpy).toHaveBeenCalledWith(
    "demo",
    "tl-large",
    expect.objectContaining({
      operations: [{ op: "set_transition", clip: "c1", transition: { type: "dissolve", duration: 0.5 } }],
    }),
  );
});

it("250 片段修剪拖动在稳态 pointermove 期间零 React 重渲染，松手提交精确裁切且 Esc 干净复位", async () => {
  let tracksCommits = 0;
  const editSpy = vi.spyOn(API, "editTimeline").mockResolvedValue({ revision: 2 } as never);
  renderLargeTimeline({ onTracksRender: () => { tracksCommits++; } });
  const scroller = await screen.findByTestId("edit-tracks");
  const c1 = await screen.findByRole("button", { name: /^片段 E1S001/ });
  const c2 = scroller.querySelector<HTMLElement>('[data-clip-id="c2"]')!;
  const canvas = c1.closest<HTMLElement>("[style*='--tracks-w']")!;
  c1.setPointerCapture = vi.fn();

  const initialTracksW = canvas.style.getPropertyValue("--tracks-w");
  const initialC1Width = c1.style.width;
  const outHandle = c1.querySelector<HTMLElement>('[data-handle="out"]')!;

  // 1) 按下并跨越 4px 阈值进入试排
  expect(screen.getByTestId("export-rev")).toHaveTextContent("1");
  fireEvent.pointerDown(outHandle, { pointerId: 10, button: 0, clientX: 100 });
  fireEvent.pointerMove(c1, { pointerId: 10, clientX: 106 });
  expect(screen.getByTestId("export-rev")).toHaveTextContent("none");
  expect(scroller.querySelectorAll(".edit-cut")).toHaveLength(0);
  expect(c2.style.transform).toContain("translate3d(");

  // 2) 后续连续 8 次稳态 pointermove：零 EditTracks React 重渲染，且 --tracks-w 不抖动
  tracksCommits = 0;
  for (let step = 1; step <= 8; step++) {
    fireEvent.pointerMove(c1, { pointerId: 10, clientX: 106 + step * 2 });
  }
  expect(tracksCommits).toBe(0);
  expect(canvas.style.getPropertyValue("--tracks-w")).toBe(initialTracksW);
  expect(c1.style.width).not.toBe(initialC1Width);

  // 3) Esc 取消：恢复 c1 宽度与 c2 transform，且不提交
  fireEvent.keyDown(scroller, { key: "Escape" });
  expect(screen.getByTestId("export-rev")).toHaveTextContent("1");
  expect(c1.style.width).toBe(initialC1Width);
  expect(c2.style.transform).toBe("");
  expect(editSpy).not.toHaveBeenCalled();

  // 4) 真正修剪并松手：按最新 dx 提交 set_trim
  fireEvent.pointerDown(outHandle, { pointerId: 11, button: 0, clientX: 100 });
  fireEvent.pointerMove(c1, { pointerId: 11, clientX: 112 }); // +12px @ 12pps = +1s
  fireEvent.pointerUp(c1, { pointerId: 11, clientX: 112 });
  expect(editSpy).toHaveBeenCalledWith(
    "demo",
    "tl-large",
    expect.objectContaining({
      operations: [{ op: "set_trim", clip: "c1", trim: { source_in: 0, source_out: 5 } }],
    }),
  );
});

it("250 片段时间线点击切换选中片段不会触发额外手势重渲染或挂载转场弹层", async () => {
  let tracksCommits = 0;
  renderLargeTimeline({ onTracksRender: () => { tracksCommits++; } });
  const scroller = await screen.findByTestId("edit-tracks");
  await screen.findByRole("button", { name: /^片段 E1S001/ });

  const c2 = scroller.querySelector<HTMLButtonElement>('[data-clip-id="c2"]')!;
  c2.setPointerCapture = vi.fn();
  tracksCommits = 0;

  fireEvent.pointerDown(c2, { pointerId: 20, button: 0, clientX: 80 });
  fireEvent.pointerUp(c2, { pointerId: 20, clientX: 80 });

  expect(c2).toHaveAttribute("aria-pressed", "true");
  // pointerDown/pointerUp 不再为未拖动点击触发额外 gesture state 重渲染，仅 1 次选中提交
  expect(tracksCommits).toBe(1);
  expect(document.querySelectorAll('[data-slot="popover-content"]')).toHaveLength(0);
  expect(scroller.querySelectorAll(".edit-cut").length).toBeLessThan(60);
});

it("缩放时保持播放头在视口内同一水平位置并同步更新可见窗口", async () => {
  let playerRef: ReturnType<typeof usePreviewPlayer> | null = null;
  renderLargeTimeline({ onPlayerReady: (player) => { playerRef = player; } });
  const scroller = await screen.findByTestId("edit-tracks");
  await screen.findByRole("button", { name: /^片段 E1S001/ });

  // 将播放头定位到 t = 100s（12pps 下位于 1200px），滚到 scrollLeft = 1000（播放头距左 200px）
  act(() => { playerRef!.seek(100); });
  scroller.scrollLeft = 1000;
  fireEvent.scroll(scroller);

  // 从 zoom=0 (12pps) 放大到 zoom=1 (24pps)：scrollLeft 应增加 100 * (24 - 12) = 1200 -> 2200
  fireEvent.click(screen.getByRole("button", { name: "放大" }));
  expect(scroller.scrollLeft).toBe(2200);
  // 100s 处片段 c26 应在缩放后的视窗中立即挂载
  expect(scroller.querySelector('[data-clip-id="c26"]')).not.toBeNull();
});

it("修剪拖动在滚屏、pointercancel、window blur 与卸载时均彻底清理内联宽高和位移覆盖", async () => {
  const editSpy = vi.spyOn(API, "editTimeline").mockResolvedValue({ revision: 2 } as never);
  const { unmount } = renderLargeTimeline();
  const scroller = await screen.findByTestId("edit-tracks");
  const c1 = await screen.findByRole("button", { name: /^片段 E1S001/ });
  const c2 = scroller.querySelector<HTMLElement>('[data-clip-id="c2"]')!;
  c1.setPointerCapture = vi.fn();

  const initialC1Width = c1.style.width;
  const outHandle = () => c1.querySelector<HTMLElement>('[data-handle="out"]')!;

  // 1) 修剪中滚屏 + pointercancel：已偏移及新挂载的后续片段全部清零
  fireEvent.pointerDown(outHandle(), { pointerId: 30, button: 0, clientX: 100 });
  fireEvent.pointerMove(c1, { pointerId: 30, clientX: 112 });
  expect(c2.style.transform).toContain("translate3d(");
  scroller.scrollLeft = 900;
  fireEvent.scroll(scroller);
  const c25 = scroller.querySelector<HTMLElement>('[data-clip-id="c25"]')!;
  expect(c25).not.toBeNull();
  expect(c25.style.transform).toContain("translate3d(");

  fireEvent.pointerCancel(c1, { pointerId: 30 });
  expect(c1.style.width).toBe(initialC1Width);
  expect(c2.style.transform).toBe("");
  expect(c25.style.transform).toBe("");
  expect(screen.getByTestId("export-rev")).toHaveTextContent("1");
  expect(editSpy).not.toHaveBeenCalled();

  // 滚回起点
  scroller.scrollLeft = 0;
  fireEvent.scroll(scroller);

  // 2) window blur 取消：不遗留试排状态和内联样式
  fireEvent.pointerDown(outHandle(), { pointerId: 31, button: 0, clientX: 100 });
  fireEvent.pointerMove(c1, { pointerId: 31, clientX: 110 });
  expect(screen.getByTestId("export-rev")).toHaveTextContent("none");
  expect(c2.style.transform).toContain("translate3d(");

  act(() => { window.dispatchEvent(new Event("blur")); });
  expect(c1.style.width).toBe(initialC1Width);
  expect(c2.style.transform).toBe("");
  expect(screen.getByTestId("export-rev")).toHaveTextContent("1");
  expect(editSpy).not.toHaveBeenCalled();

  // 3) 拖动中组件卸载：不抛异常
  fireEvent.pointerDown(outHandle(), { pointerId: 32, button: 0, clientX: 100 });
  fireEvent.pointerMove(c1, { pointerId: 32, clientX: 110 });
  expect(() => unmount()).not.toThrow();
  expect(editSpy).not.toHaveBeenCalled();
});

it("共享转场弹层支持从切点 A 直接切到切点 B、滚出视口仍固定锚点、Esc 归还焦点且删邻片自动关闭", async () => {
  const editSpy = vi.spyOn(API, "editTimeline").mockResolvedValue({ revision: 2 } as never);
  const { fixture } = renderLargeTimeline();
  const scroller = await screen.findByTestId("edit-tracks");
  await screen.findByRole("button", { name: /^片段 E1S001/ });

  const cutA = scroller.querySelector<HTMLButtonElement>('[data-cut-clip-id="c1"]')!;
  const cutB = scroller.querySelector<HTMLButtonElement>('[data-cut-clip-id="c2"]')!;

  // 打开切点 A 后直接点击切点 B：保持单个弹层且锚定到 B
  fireEvent.click(cutA);
  expect(cutA).toHaveAttribute("aria-expanded", "true");
  expect(document.querySelectorAll('[data-slot="popover-content"]')).toHaveLength(1);

  fireEvent.pointerDown(cutB);
  fireEvent.click(cutB);
  expect(cutA).toHaveAttribute("aria-expanded", "false");
  expect(cutB).toHaveAttribute("aria-expanded", "true");
  expect(document.querySelectorAll('[data-slot="popover-content"]')).toHaveLength(1);

  // 将切点 B 滚出视口很远：切点 B 仍被固定在 DOM 中，弹层保持挂载
  scroller.scrollLeft = 5000;
  fireEvent.scroll(scroller);
  expect(cutB.isConnected).toBe(true);
  expect(document.querySelectorAll('[data-slot="popover-content"]')).toHaveLength(1);

  // Esc 关闭弹层并将焦点归还切点 B
  fireEvent.keyDown(document.body, { key: "Escape" });
  expect(document.querySelectorAll('[data-slot="popover-content"]')).toHaveLength(0);
  expect(cutB).toHaveAttribute("aria-expanded", "false");
  expect(document.activeElement).toBe(cutB);

  // 滚回起点，再次打开切点 B 并提交“叠化”，确认提交给 c2 而非 c1
  scroller.scrollLeft = 0;
  fireEvent.scroll(scroller);
  fireEvent.click(cutB);
  fireEvent.click(screen.getByRole("button", { name: "叠化" }));
  expect(editSpy).toHaveBeenCalledWith(
    "demo",
    fixture.timeline.id,
    expect.objectContaining({
      operations: [{ op: "set_transition", clip: "c2", transition: { type: "dissolve", duration: 0.5 } }],
    }),
  );
});

it("打开切点弹层后相邻后片段被删除时自动关闭弹层，不残留孤立锚点", async () => {
  const twoClip = buildLargeTimeline(2);
  const oneClip = buildLargeTimeline(1);
  vi.spyOn(Element.prototype, "clientWidth", "get").mockReturnValue(1200);
  vi.spyOn(HTMLElement.prototype, "offsetLeft", "get").mockReturnValue(96);
  vi.spyOn(API, "listEditTimelines").mockResolvedValue({
    timelines: [{ ...twoClip.timeline, revision: 1, updated_at: "2026-12-25T00:00:00Z" } as EditTimelineSummary],
  });
  vi.spyOn(API, "getEditTimeline").mockResolvedValue(twoClip.readout);
  vi.spyOn(API, "getEditTimelinePreviewMedia").mockResolvedValue(twoClip.media);

  const location = parseStudioLocation("/app/studio/demo/episodes/1/edit", `?tl=${twoClip.timeline.id}&clip=c1`)!;
  // 直接控制传入 EditTracks 的 view，模拟后台删除 c2 后 c1 成为末尾片段
  function Controlled({ view }: { view: EditView }) {
    const player = usePreviewPlayer(view.media, () => null, [], () => null);
    return <EditTracks view={view} player={player} />;
  }

  const initialView: EditView = { readout: twoClip.readout, media: twoClip.media };
  const shrunkView: EditView = { readout: oneClip.readout, media: oneClip.media };
  const wrap = (v: EditView) => (
    <StudioContext.Provider value={{ location, go: vi.fn() } as unknown as StudioContextValue}>
      <EditSessionProvider episode={1}><Controlled view={v} /></EditSessionProvider>
    </StudioContext.Provider>
  );

  const { rerender } = render(wrap(initialView));
  const scroller = await screen.findByTestId("edit-tracks");
  await waitFor(() => expect(scroller.querySelector('[data-cut-clip-id="c1"]')).not.toBeNull());
  const cutA = scroller.querySelector<HTMLButtonElement>('[data-cut-clip-id="c1"]')!;

  fireEvent.click(cutA);
  expect(document.querySelectorAll('[data-slot="popover-content"]')).toHaveLength(1);

  // 删除 c2 后 c1 不再有切点，弹层应立即关闭且不抛异常
  rerender(wrap(shrunkView));
  expect(scroller.querySelector('[data-cut-clip-id="c1"]')).toBeNull();
  expect(document.querySelectorAll('[data-slot="popover-content"]')).toHaveLength(0);
});

it("空轨道与右边界快速缩放、视口宽度变化后标尺与多轨坐标保持精确对齐", async () => {
  // 1) 空时间线缩放不报错且保持标尺起点
  const empty = buildLargeTimeline(0);
  vi.spyOn(Element.prototype, "clientWidth", "get").mockReturnValue(1200);
  vi.spyOn(HTMLElement.prototype, "offsetLeft", "get").mockReturnValue(96);
  vi.spyOn(API, "listEditTimelines").mockResolvedValue({
    timelines: [{ ...empty.timeline, revision: 1, updated_at: "2026-12-25T00:00:00Z" } as EditTimelineSummary],
  });
  vi.spyOn(API, "getEditTimeline").mockResolvedValue(empty.readout);
  vi.spyOn(API, "getEditTimelinePreviewMedia").mockResolvedValue(empty.media);
  const emptyLoc = parseStudioLocation("/app/studio/demo/episodes/1/edit", `?tl=${empty.timeline.id}`)!;
  const emptyRender = render(
    <StudioContext.Provider value={{ location: emptyLoc, go: vi.fn() } as unknown as StudioContextValue}>
      <EditSessionProvider episode={1}><Tracks /></EditSessionProvider>
    </StudioContext.Provider>,
  );
  await screen.findByTestId("edit-tracks");
  fireEvent.click(screen.getByRole("button", { name: "缩小" }));
  fireEvent.click(screen.getByRole("button", { name: "放大" }));
  expect(screen.getByTestId("edit-ruler")).toHaveTextContent("0s");
  emptyRender.unmount();

  // 2) 250 片段滚到最右端后连续缩小：scrollLeft 夹紧到新右边界，末尾片段 c250 持续可见且与多轨对齐
  const resizeCallbacks: ResizeObserverCallback[] = [];
  let mockClientWidth = 1200;
  const OriginalResizeObserver = globalThis.ResizeObserver;
  globalThis.ResizeObserver = class {
    constructor(cb: ResizeObserverCallback) { resizeCallbacks.push(cb); }
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;
  try {
    renderLargeTimeline();
    vi.spyOn(Element.prototype, "clientWidth", "get").mockImplementation(() => mockClientWidth);
    const scroller = await screen.findByTestId("edit-tracks");
    await screen.findByRole("button", { name: /^片段 E1S001/ });

    // 先放大到 zoom=2 (48pps)，滚到最右端查看 c250（996s * 48 = 47808px）
    fireEvent.click(screen.getByRole("button", { name: "放大" }));
    fireEvent.click(screen.getByRole("button", { name: "放大" }));
    scroller.scrollLeft = 47000;
    fireEvent.scroll(scroller);
    expect(scroller.querySelector('[data-clip-id="c250"]')).not.toBeNull();

    // 播放头仍在 0s 时点击缩小（48pps -> 24pps）：scrollLeft 夹紧而非悬空，c250 仍在视窗内且坐标精确
    fireEvent.click(screen.getByRole("button", { name: "缩小" }));
    const c250 = scroller.querySelector<HTMLElement>('[data-clip-id="c250"]')!;
    expect(c250).not.toBeNull();
    expect(c250.style.left).toBe(`${996 * 24}px`);
    expect(scroller.scrollLeft).toBeLessThanOrEqual(1004 * 24 - (1200 - 96));

    // 校验同刻度下旁白、字幕、音频与视频片段严格同源对齐
    const sub250 = screen.getByRole("button", { name: "旁白 250A" });
    expect(sub250.style.left).toBe(`${996 * 24}px`);

    // 视口变宽触发 ResizeObserver，视窗随之扩展并渲染更左侧的片段
    expect(scroller.querySelector('[data-clip-id="c230"]')).toBeNull();
    mockClientWidth = 2000;
    act(() => {
      for (const cb of resizeCallbacks) cb([], {} as ResizeObserver);
    });
    expect(scroller.querySelector('[data-clip-id="c230"]')).not.toBeNull();
  } finally {
    globalThis.ResizeObserver = OriginalResizeObserver;
  }
});
