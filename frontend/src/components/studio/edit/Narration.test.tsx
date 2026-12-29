import { useState } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { API } from "@/api";
import * as versions from "@/api/versions";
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

function openTimeline(configured = true) {
  const file = "opening.json";
  useProjectsStore.setState({
    currentProjectName: "demo",
    currentProjectData: {
      title: "Demo", style: "", content_mode: "narration", characters: {}, narration_delivery: "use_tts",
      ...(configured && { audio_backend: "provider/model", narration_voice: "Alice" }),
      episodes: [{ episode: 1, title: "开场", script_file: "scripts/" + file, script_status: "generated" }],
    },
    currentScripts: { [file]: {
      episode: 1, title: "开场", content_mode: "narration", novel: { title: "", chapter: "" }, segments: [makeNarrationSegment()],
    } },
    activeEpisodeScript: { projectName: "demo", episode: 1, status: "ready", scriptFile: file, revision: 1, error: null, generation: 1 },
  });
  const timeline = { id: "tl-1", name: "初剪", episode: 1 };
  const readout: EditTimelineReadout = {
    timeline, schema_version: 3, revision: 1, latest_revision: 1, duration: 5, audio_clips: [],
    clips: [{ id: "c1", source_kind: "shot", unit_id: "E1S01", status: "ready", start: 0, duration: 5, video_version: 1,
      source_duration: 5, trim: null, source_volume: 0.3, hold: 0, carries_narration: true, narration: null, reason: null, transition_to_next: null }],
    issues: [{ code: "narration_missing", applies_to: "with_narration", severity: "blocking", clip_ids: ["c1"], unit_id: "E1S01", params: {} }],
  };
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
  fireEvent.click(await screen.findByRole("button", { name: /在检查器生成配音/ }));
  fireEvent.click(await screen.findByRole("button", { name: "生成旁白配音" }));
  expect(submit).toHaveBeenCalledWith("demo", "opening.json", "E1S01");
});

it("带旁白导出没有视频缺口时仍可补齐本集配音，切换为不带旁白时隐藏入口", async () => {
  const submit = vi.spyOn(API, "generateMissingTts").mockResolvedValue({ success: true, task_ids_by_segment: { E1S01: "tts" }, deduped: false, message: "ok" });
  openTimeline();
  const open = screen.getByRole("button", { name: "导出" });
  await waitFor(() => expect(open).toBeEnabled());
  fireEvent.click(open);
  expect(await screen.findByText("缺少旁白配音（1 段）")).toBeVisible();
  fireEvent.click(screen.getByRole("radio", { name: "不带旁白" }));
  expect(screen.queryByText(/缺少旁白配音/)).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("radio", { name: "带旁白" }));
  fireEvent.click(await screen.findByRole("button", { name: /补齐本集旁白配音/ }));
  await waitFor(() => expect(submit).toHaveBeenCalledWith("demo", "opening.json"));
});

it("项目继承的全局 TTS 为空时，从导出直接进入项目配音设置", async () => {
  const submit = vi.spyOn(API, "generateMissingTts");
  openTimeline(false);
  const open = screen.getByRole("button", { name: "导出" });
  await waitFor(() => expect(open).toBeEnabled());
  fireEvent.click(open);
  fireEvent.click(await screen.findByRole("button", { name: "设置旁白配音" }));
  expect(await screen.findByText("voice")).toBeVisible();
  expect(submit).not.toHaveBeenCalled();
});

it("导出复核返回前切换为不带旁白时，不再提交整集旁白配音", async () => {
  const submit = vi.spyOn(API, "generateMissingTts");
  openTimeline();
  const open = screen.getByRole("button", { name: "导出" });
  await waitFor(() => expect(open).toBeEnabled());
  fireEvent.click(open);
  const fill = await screen.findByRole("button", { name: /补齐本集旁白配音/ });
  let resolveCheck!: (value: EditTimelineReadout) => void;
  const readout = await API.getEditTimeline("demo", "tl-1");
  vi.spyOn(API, "getEditTimeline").mockReturnValueOnce(new Promise(resolve => { resolveCheck = resolve; }));
  fireEvent.click(fill);
  fireEvent.click(screen.getByRole("radio", { name: "不带旁白" }));
  resolveCheck(readout);
  await Promise.resolve();
  await Promise.resolve();
  expect(submit).not.toHaveBeenCalled();
});
