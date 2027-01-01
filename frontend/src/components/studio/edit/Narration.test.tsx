import { useState } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { API } from "@/api";
import * as versions from "@/api/versions";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { useTasksStore } from "@/stores/tasks-store";
import { createDeferred } from "@/test/deferred";
import { makeNarrationSegment } from "@/test/factories";
import type { EditTimelinePreviewMedia, EditTimelineReadout, EditTimelineSummary } from "@/types/edit-timeline";
import { editShotDraft, useShotDrafts } from "../shots/shot-draft";
import { useStudioStore } from "../studio-store";
import { StudioExport } from "../StudioExport";
import { StudioContext, type StudioContextValue } from "../studio-context";
import { parseStudioLocation } from "../studio-location";
import { EditInspector } from "./EditInspector";
import { EditSessionProvider } from "./edit-session";

afterEach(() => {
  vi.restoreAllMocks();
  useStudioStore.setState({ viewState: {} });
  useShotDrafts.setState({ drafts: {} });
  useProjectsStore.setState(useProjectsStore.getInitialState(), true);
  useTasksStore.setState(useTasksStore.getInitialState(), true);
});

function openTimeline({ setup = "ready", carrier = true, videoMissing = false, audio = false, selected = false, surface = "inspector" }: {
  setup?: "ready" | "post" | "unconfigured";
  carrier?: boolean;
  videoMissing?: boolean;
  audio?: boolean;
  selected?: boolean;
  surface?: "inspector" | "export";
} = {}) {
  const file = "opening.json";
  const path = "audio/E1S01.wav";
  const segment = makeNarrationSegment();
  if (audio) segment.generated_assets = {
    narration_audio: path, status: "completed", storyboard_image: null, storyboard_last_image: null,
    video_clip: null, video_thumbnail: null, video_uri: null,
  };
  useProjectsStore.setState({
    assetFingerprints: audio ? { [path]: 37 } : {},
    currentProjectName: "demo",
    currentProjectData: {
      title: "Demo", style: "", content_mode: "narration", characters: {}, narration_delivery: setup === "post" ? "post_production" : "use_tts",
      ...(setup === "ready" && { audio_backend: "provider/model", narration_voice: "Alice" }),
      episodes: [{ episode: 1, title: "开场", script_file: "scripts/" + file, script_status: "generated" }],
    },
    currentScripts: { [file]: {
      episode: 1, title: "开场", content_mode: "narration", novel: { title: "", chapter: "" }, segments: [segment, makeNarrationSegment({ segment_id: "E1S02" })],
    } },
    activeEpisodeScript: { projectName: "demo", episode: 1, status: "ready", scriptFile: file, revision: 1, error: null, generation: 1 },
  });
  const timeline = { id: "tl-1", name: "初剪", episode: 1 };
  const readout: EditTimelineReadout = {
    timeline, schema_version: 3, revision: 1, latest_revision: 1, duration: 5, audio_clips: [],
    clips: [{ id: "c1", source_kind: "shot", unit_id: "E1S01", status: videoMissing ? "video_missing" : "ready", start: 0, duration: 5, video_version: videoMissing ? null : 1,
      source_duration: 5, trim: null, source_volume: 0.3, hold: 0, carries_narration: carrier, narration: audio ? { start: 0, end: 4 } : null, reason: null, transition_to_next: null }],
    issues: audio || setup === "post" ? [] : [{ code: "narration_missing", applies_to: "with_narration", severity: "blocking", clip_ids: ["c1"], unit_id: "E1S01", params: {} }],
  };
  if (!carrier) {
    readout.issues = [{ code: "hold_too_long", applies_to: "all", severity: "warning", clip_ids: ["c1"], unit_id: "E1S01",
      params: { hold: 3, limit: 2 } }];
  }
  vi.spyOn(API, "listEditTimelines").mockResolvedValue({ timelines: [{ ...timeline, revision: 1 } as EditTimelineSummary] });
  const getTimeline = vi.spyOn(API, "getEditTimeline").mockResolvedValue(readout);
  vi.spyOn(API, "getEditTimelinePreviewMedia").mockResolvedValue({ revision: 1 } as EditTimelinePreviewMedia);
  if (surface === "export") {
    vi.spyOn(API, "getFinalCutStatus").mockResolvedValue({ status: "missing" } as Awaited<ReturnType<typeof API.getFinalCutStatus>>);
    vi.spyOn(API, "listTasks").mockResolvedValue({ items: [], total: 0, page: 1, page_size: 50 });
  } else {
    vi.spyOn(versions, "shotEvaluations").mockResolvedValue({});
  }
  vi.spyOn(API, "getSystemConfig").mockResolvedValue({
    settings: { default_image_backend: "", default_video_backend: "", video_generate_audio: true, video_poll_timeout_seconds: 60 },
    options: { image_backends: [], video_backends: [], text_backends: [] },
  });
  vi.spyOn(API, "estimateGeneration").mockResolvedValue(audio
    ? { targets: [], skipped: [{ unit_id: "E1S01", reason: "reuse" }], unpriced_count: 0, estimated_cost: null }
    : { targets: [{ unit_id: "E1S01" }], skipped: [], unpriced_count: 1, estimated_cost: null });
  function Studio() {
    const [location, go] = useState(parseStudioLocation("/app/studio/demo/episodes/1/edit", selected ? "?tl=tl-1&clip=c1" : "?tl=tl-1")!);
    return <StudioContext.Provider value={{ location, go } as StudioContextValue}>
      {location.view === "settings" ? location.settingsTab : (
        <EditSessionProvider episode={1}>
          {surface === "export" ? <StudioExport /> : <EditInspector />}
        </EditSessionProvider>
      )}
    </StudioContext.Provider>;
  }
  render(<Studio />);
  return { getTimeline, readout };
}

it("点击缺配音问题后，视频已就绪的片段也能生成本镜旁白", async () => {
  const submit = vi.spyOn(API, "generateTts").mockResolvedValue({ task_id: "tts", deduped: false });
  openTimeline();
  fireEvent.click(await screen.findByRole("button", { name: /缺少旁白配音，请生成配音/ }));
  expect(await screen.findByRole("heading", { name: "旁白配音" })).toBeVisible();
  expect(screen.getByText("尚未生成旁白配音")).toBeVisible();
  const generate = screen.getByRole("button", { name: "生成配音" });
  fireEvent.click(generate);
  expect(generate).toBeDisabled();
  expect(screen.getByText("正在生成旁白配音")).toBeVisible();
  expect(submit).toHaveBeenCalledWith("demo", "opening.json", "E1S01");
});

it("视频和旁白都缺失时，片段同时提供配音和分镜图操作", async () => {
  const submit = vi.spyOn(API, "generateTts").mockResolvedValue({ task_id: "tts", deduped: false });
  openTimeline({ videoMissing: true });
  fireEvent.click(await screen.findByRole("button", { name: /缺少旁白配音，请生成配音/ }));
  const generate = await screen.findByRole("button", { name: "生成配音" });
  const storyboard = screen.getByRole("button", { name: /生成分镜图/ });
  await waitFor(() => expect(storyboard).toBeEnabled());
  fireEvent.click(generate);
  expect(submit).toHaveBeenCalledWith("demo", "opening.json", "E1S01");
  expect(storyboard).toBeEnabled();
});

it("旁白可试听时从标题旁重新生成本镜配音", async () => {
  const submit = vi.spyOn(API, "generateTts").mockResolvedValue({ task_id: "tts", deduped: false });
  openTimeline({ audio: true, selected: true });
  expect(await screen.findByRole("button", { name: "播放" })).toHaveAccessibleDescription("旁白正文");
  const heading = screen.getByRole("heading", { name: "旁白配音" });
  const regenerate = screen.getByRole("button", { name: "重新生成" });
  expect(heading.parentElement).toContainElement(regenerate);
  expect(screen.queryByText("尚未生成旁白配音")).not.toBeInTheDocument();
  fireEvent.click(regenerate);
  expect(submit).toHaveBeenCalledWith("demo", "opening.json", "E1S01");
});

it("后期配音保留已有音频的试听，不显示生成或设置操作", async () => {
  openTimeline({ setup: "post", audio: true, selected: true });
  expect(await screen.findByRole("button", { name: "播放" })).toBeVisible();
  expect(screen.queryByRole("button", { name: /生成|配音设置/ })).not.toBeInTheDocument();
});

it.each([
  ["post", /当前使用后期配音/, "配音设置"],
  ["unconfigured", /需先配置配音模型和音色/, "去配音设置"],
] as const)("缺少音频且项目为 %s 时，可直接进入配音设置", async (setup, hint, name) => {
  openTimeline({ setup, selected: true });
  expect(await screen.findByText(hint)).toBeVisible();
  expect(screen.queryByRole("button", { name: "生成配音" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name }));
  expect(await screen.findByText("voice")).toBeVisible();
});

it.each([
  ["生成配音", false],
  ["重新生成", true],
] as const)("分镜有未保存改动时禁用「%s」", async (name, audio) => {
  editShotDraft({ project: "demo", episode: 1, file: "opening.json", kind: "segments", id: "E1S01" },
    { novel_text: "旁白正文" }, 1, { novel_text: "修改后的旁白" });
  openTimeline({ audio, selected: true });
  expect(await screen.findByRole("button", { name })).toBeDisabled();
  expect(screen.getByText("保存改动后再生成")).toBeVisible();
});

it("带旁白导出只补齐当前时间线缺口，切换为不带旁白时隐藏入口", async () => {
  const submit = vi.spyOn(API, "submitGeneration").mockResolvedValue({ generation_batch: {
    batch_id: "b", project: "demo", members: [], skipped: [{ unit_id: "E1S01" }], done: true,
  } });
  openTimeline({ surface: "export" });
  const open = screen.getByRole("button", { name: "导出" });
  await waitFor(() => expect(open).toBeEnabled());
  fireEvent.click(open);
  expect(await screen.findByText("缺少 1 段旁白配音")).toBeVisible();
  fireEvent.click(screen.getByRole("radio", { name: "不带旁白" }));
  expect(screen.queryByText("缺少 1 段旁白配音")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "补齐 1 段旁白" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("radio", { name: "带旁白" }));
  fireEvent.click(await screen.findByRole("button", { name: /补齐 1 段旁白/ }));
  await waitFor(() => expect(submit).toHaveBeenCalledWith("demo", {
    scope: "batch", action: "narration_audio", episode_id: 1, unit_ids: ["E1S01"], force: false,
  }));
});

it("项目继承的全局 TTS 为空时，从导出直接进入项目配音设置", async () => {
  const submit = vi.spyOn(API, "submitGeneration");
  openTimeline({ setup: "unconfigured", surface: "export" });
  const open = screen.getByRole("button", { name: "导出" });
  await waitFor(() => expect(open).toBeEnabled());
  fireEvent.click(open);
  fireEvent.click(await screen.findByRole("button", { name: "去配音设置" }));
  expect(await screen.findByText("voice")).toBeVisible();
  expect(submit).not.toHaveBeenCalled();
});

it("导出复核返回前切换为不带旁白时，取消本次补齐配音", async () => {
  const submit = vi.spyOn(API, "submitGeneration");
  const { getTimeline, readout } = openTimeline({ surface: "export" });
  const open = screen.getByRole("button", { name: "导出" });
  await waitFor(() => expect(open).toBeEnabled());
  fireEvent.click(open);
  const fill = await screen.findByRole("button", { name: /补齐 1 段旁白/ });
  await waitFor(() => expect(fill).toBeEnabled());
  const recheck = createDeferred<EditTimelineReadout>();
  getTimeline.mockClear();
  getTimeline.mockReturnValueOnce(recheck.promise);
  fireEvent.click(fill);
  expect(getTimeline).toHaveBeenCalledWith("demo", "tl-1", { signal: expect.any(AbortSignal) });
  expect(screen.getByRole("button", { name: "正在生成旁白配音" })).toBeDisabled();
  fireEvent.click(screen.getByRole("radio", { name: "不带旁白" }));
  await act(async () => recheck.resolve(readout));
  expect(submit).not.toHaveBeenCalled();
});

it("未承载旁白的片段不显示配音操作", async () => {
  openTimeline({ carrier: false });
  fireEvent.click(await screen.findByRole("button", { name: /定格 3s/ }));
  expect(await screen.findByTestId("edit-clip-inspector")).toBeVisible();
  expect(screen.queryByRole("heading", { name: "旁白配音" })).not.toBeInTheDocument();
});

it("导出补齐配音请求失败后提示原因并可重试", async () => {
  const toast = vi.spyOn(useAppStore.getState(), "pushToast").mockImplementation(() => {});
  vi.spyOn(API, "submitGeneration").mockRejectedValue(new Error("队列暂不可用"));
  openTimeline({ surface: "export" });
  const open = screen.getByRole("button", { name: "导出" });
  await waitFor(() => expect(open).toBeEnabled());
  fireEvent.click(open);
  const fill = await screen.findByRole("button", { name: "补齐 1 段旁白" });
  await waitFor(() => expect(fill).toBeEnabled());
  fireEvent.click(fill);
  await waitFor(() => expect(toast).toHaveBeenCalledWith("队列暂不可用", "error"));
  expect(fill).toBeEnabled();
});
