import { useState } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { API } from "@/api";
import * as versions from "@/api/versions";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { useTasksStore } from "@/stores/tasks-store";
import { makeNarrationSegment } from "@/test/factories";
import type { EditTimelinePreviewMedia, EditTimelineReadout, EditTimelineSummary } from "@/types/edit-timeline";
import { useStudioStore } from "../studio-store";
import { StudioExport } from "../StudioExport";
import { StudioContext, type StudioContextValue } from "../studio-context";
import { parseStudioLocation } from "../studio-location";
import { EditInspector } from "./EditInspector";
import { EditSessionProvider } from "./edit-session";

afterEach(() => {
  vi.restoreAllMocks();
  useStudioStore.setState({ viewState: {} });
  useProjectsStore.setState(useProjectsStore.getInitialState(), true);
  useTasksStore.setState(useTasksStore.getInitialState(), true);
});

function openTimeline(configured = true, carrier = true) {
  const file = "opening.json";
  useProjectsStore.setState({
    currentProjectName: "demo",
    currentProjectData: {
      title: "Demo", style: "", content_mode: "narration", characters: {}, narration_delivery: "use_tts",
      ...(configured && { audio_backend: "provider/model", narration_voice: "Alice" }),
      episodes: [{ episode: 1, title: "开场", script_file: "scripts/" + file, script_status: "generated" }],
    },
    currentScripts: { [file]: {
      episode: 1, title: "开场", content_mode: "narration", novel: { title: "", chapter: "" }, segments: [makeNarrationSegment(), makeNarrationSegment({ segment_id: "E1S02" })],
    } },
    activeEpisodeScript: { projectName: "demo", episode: 1, status: "ready", scriptFile: file, revision: 1, error: null, generation: 1 },
  });
  const timeline = { id: "tl-1", name: "初剪", episode: 1 };
  const readout: EditTimelineReadout = {
    timeline, schema_version: 3, revision: 1, latest_revision: 1, duration: 5, audio_clips: [],
    clips: [{ id: "c1", source_kind: "shot", unit_id: "E1S01", status: "ready", start: 0, duration: 5, video_version: 1,
      source_duration: 5, trim: null, source_volume: 0.3, hold: 0, carries_narration: carrier, narration: null, reason: null, transition_to_next: null }],
    issues: [{ code: "narration_missing", applies_to: "with_narration", severity: "blocking", clip_ids: ["c1"], unit_id: "E1S01", params: {} }],
  };
  if (!carrier) {
    readout.issues = [{ code: "hold_too_long", applies_to: "all", severity: "warning", clip_ids: ["c1"], unit_id: "E1S01",
      params: { hold: 3, limit: 2 } }];
  }
  vi.spyOn(versions, "shotEvaluations").mockResolvedValue({});
  vi.spyOn(API, "listEditTimelines").mockResolvedValue({ timelines: [{ ...timeline, revision: 1 } as EditTimelineSummary] });
  vi.spyOn(API, "getEditTimeline").mockResolvedValue(readout);
  vi.spyOn(API, "getEditTimelinePreviewMedia").mockResolvedValue({ revision: 1 } as EditTimelinePreviewMedia);
  vi.spyOn(API, "getFinalCutStatus").mockResolvedValue({ status: "missing" } as Awaited<ReturnType<typeof API.getFinalCutStatus>>);
  vi.spyOn(API, "listTasks").mockResolvedValue({ items: [], total: 0, page: 1, page_size: 50 });
  vi.spyOn(API, "getSystemConfig").mockResolvedValue({
    settings: { default_image_backend: "", default_video_backend: "", video_generate_audio: true, video_poll_timeout_seconds: 60 },
    options: { image_backends: [], video_backends: [], text_backends: [] },
  });
  vi.spyOn(API, "estimateGeneration").mockResolvedValue({ targets: [{ unit_id: "E1S01" }], skipped: [], unpriced_count: 1, estimated_cost: null });
  function Studio() {
    const [location, go] = useState(parseStudioLocation("/app/studio/demo/episodes/1/edit", "?tl=tl-1")!);
    return <StudioContext.Provider value={{ location, go } as StudioContextValue}>
      {location.view === "settings" ? location.settingsTab : (
        <EditSessionProvider episode={1}><EditInspector /><StudioExport /></EditSessionProvider>
      )}
    </StudioContext.Provider>;
  }
  render(<Studio />);
}

it("点击缺配音问题后，视频已就绪的片段也能生成本镜旁白", async () => {
  const submit = vi.spyOn(API, "generateTts").mockResolvedValue({ task_id: "tts", deduped: false });
  openTimeline();
  fireEvent.click(await screen.findByRole("button", { name: /缺少旁白配音，请生成配音/ }));
  expect(await screen.findByRole("heading", { name: "旁白配音" })).toBeVisible();
  expect(screen.getByText("缺配音")).toBeVisible();
  fireEvent.click(await screen.findByRole("button", { name: "生成旁白配音" }));
  expect(submit).toHaveBeenCalledWith("demo", "opening.json", "E1S01");
});

it("带旁白导出只补齐当前时间线缺口，切换为不带旁白时隐藏入口", async () => {
  const submit = vi.spyOn(API, "submitGeneration").mockResolvedValue({ generation_batch: {
    batch_id: "b", project: "demo", members: [], skipped: [{ unit_id: "E1S01" }], done: true,
  } });
  openTimeline();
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
  openTimeline(false);
  const open = screen.getByRole("button", { name: "导出" });
  await waitFor(() => expect(open).toBeEnabled());
  fireEvent.click(open);
  fireEvent.click(await screen.findByRole("button", { name: "去配音设置" }));
  expect(await screen.findByText("voice")).toBeVisible();
  expect(submit).not.toHaveBeenCalled();
});

it("导出复核返回前切换为不带旁白时，取消本次补齐配音", async () => {
  const submit = vi.spyOn(API, "submitGeneration");
  openTimeline();
  const open = screen.getByRole("button", { name: "导出" });
  await waitFor(() => expect(open).toBeEnabled());
  fireEvent.click(open);
  const fill = await screen.findByRole("button", { name: /补齐 1 段旁白/ });
  let resolveCheck!: (value: EditTimelineReadout) => void;
  const readout = await API.getEditTimeline("demo", "tl-1");
  vi.spyOn(API, "getEditTimeline").mockReturnValueOnce(new Promise(resolve => { resolveCheck = resolve; }));
  await waitFor(() => expect(fill).toBeEnabled());
  fireEvent.click(fill);
  expect(screen.getByRole("button", { name: "正在生成旁白配音" })).toBeDisabled();
  fireEvent.click(screen.getByRole("radio", { name: "不带旁白" }));
  resolveCheck(readout);
  await Promise.resolve();
  await Promise.resolve();
  expect(submit).not.toHaveBeenCalled();
});

it("未承载旁白的片段不显示配音操作", async () => {
  openTimeline(true, false);
  fireEvent.click(await screen.findByRole("button", { name: /定格 3s/ }));
  expect(await screen.findByTestId("edit-clip-inspector")).toBeVisible();
  expect(screen.queryByRole("heading", { name: "旁白配音" })).not.toBeInTheDocument();
});

it("导出补齐配音请求失败后提示原因并可重试", async () => {
  const toast = vi.spyOn(useAppStore.getState(), "pushToast").mockImplementation(() => {});
  vi.spyOn(API, "submitGeneration").mockRejectedValue(new Error("队列暂不可用"));
  openTimeline();
  const open = screen.getByRole("button", { name: "导出" });
  await waitFor(() => expect(open).toBeEnabled());
  fireEvent.click(open);
  const fill = await screen.findByRole("button", { name: "补齐 1 段旁白" });
  await waitFor(() => expect(fill).toBeEnabled());
  fireEvent.click(fill);
  await waitFor(() => expect(toast).toHaveBeenCalledWith("队列暂不可用", "error"));
  expect(fill).toBeEnabled();
});
