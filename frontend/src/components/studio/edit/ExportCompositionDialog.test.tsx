import { act, fireEvent, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiRequestError } from "@/api/errors";
import { API } from "@/api";
import { StudioExport } from "@/components/studio/StudioExport";
import { StudioContext, type StudioContextValue } from "@/components/studio/studio-context";
import { useStudioStore } from "@/components/studio/studio-store";
import { EditSessionProvider, useEditSession } from "@/components/studio/edit/edit-session";
import type { EditTimelineIssue, EditTimelinePreviewMedia, EditTimelineReadout, EditTimelineSummary } from "@/types/edit-timeline";
import { buildEntityRevisionKey } from "@/utils/projects/project-changes";
import { createDeferred } from "@/test/deferred";
import { seedTasks } from "@/test/task-state";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import type { EpisodeScript, FinalCutStatus, JianyingDraftStatus, TaskItem } from "@/types";
import { useRenderArtifact } from "./render/useRenderArtifact";
import { ExportCompositionDialog } from "./ExportCompositionDialog";

function finalCut(overrides: Partial<FinalCutStatus> = {}): FinalCutStatus {
  return {
    episode: 1,
    timeline_id: "tl-1",
    narration: "without_narration",
    subtitles: "burned_subtitles",
    status: "missing",
    artifact_path: "renders/episode_1/tl-1/final_cut.without_narration.burned_subtitles.mp4",
    version: null,
    rendered_at: null,
    download_url: null,
    ...overrides,
  };
}

function draft(overrides: Partial<JianyingDraftStatus> = {}): JianyingDraftStatus {
  return {
    episode: 1,
    timeline_id: "tl-1",
    narration: "without_narration",
    status: "missing",
    artifact_path: "renders/episode_1/tl-1/jianying_draft.without_narration.zip",
    version: null,
    rendered_at: null,
    ...overrides,
  };
}

function task(status: TaskItem["status"], overrides: Partial<TaskItem> = {}): TaskItem {
  return { task_id: "task-1", task_type: "render_final_cut", status, error_message: null, payload: { revision: 1 }, ...overrides } as TaskItem;
}

const NARRATION_MISSING: EditTimelineIssue = {
  code: "narration_missing",
  severity: "blocking",
  applies_to: "with_narration",
  clip_ids: ["c4"],
  unit_id: "E1S04",
  params: {},
};

const NARRATION_OVERRUN: EditTimelineIssue = {
  code: "narration_overrun",
  severity: "warning",
  applies_to: "with_narration",
  clip_ids: ["c1"],
  unit_id: "E1S01",
  params: { cause: "timeline_end", overflow: 1.5 },
};

const MISSING_GLYPHS: EditTimelineIssue = {
  code: "subtitle_missing_glyphs",
  severity: "warning",
  applies_to: "all",
  clip_ids: ["c1"],
  unit_id: "E1S01",
  params: { characters: "𰻞" },
};

function seedEpisodeScript() {
  useProjectsStore.setState({
    currentScripts: {
      "episode_1.json": {
        episode: 1,
        segments: ["E1S01", "E1S02", "E1S04", "E1S03"].map((segment_id) => ({ segment_id })),
      },
    } as unknown as Record<string, EpisodeScript>,
  });
}

function renderDialog({
  issues = [],
  narrationAvailable = false,
}: { issues?: EditTimelineIssue[]; narrationAvailable?: boolean } = {}) {
  return render(
    <ExportCompositionDialog
      open
      onClose={vi.fn()}
      projectName="demo"
      timelineId="tl-1"
      timelineName="初剪" revision={1} counts={{ video: 1, image: 0, placeholder: 0 }}
      issues={issues}
      labels={new Map([["c1", "开场"], ["c4", "转折"]])}
      onSelectClip={vi.fn()}
      narrationAvailable={narrationAvailable}
    />,
  );
}

describe("ExportCompositionDialog", () => {
  beforeEach(() => {
    localStorage.clear();
    useAppStore.setState({ toast: null });
    seedEpisodeScript();
    vi.spyOn(API, "getEditTimeline").mockResolvedValue({ latest_revision: 1 } as EditTimelineReadout);
    vi.spyOn(API, "listTasks").mockResolvedValue({ items: [], total: 0, page: 1, page_size: 50 });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("浏览器禁用存储时仍可填写路径并下载剪映草稿", async () => {
    const deny = () => { throw new DOMException("Denied", "SecurityError"); };
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(deny);
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(deny);
    vi.spyOn(API, "getFinalCutStatus").mockResolvedValue(finalCut());
    vi.spyOn(API, "getJianyingDraftStatus").mockResolvedValue(draft({ status: "current", version: 1 }));
    vi.spyOn(API, "requestRenderToken").mockResolvedValue({ download_token: "fake", expires_in: 30 });

    renderDialog();
    await userEvent.click(screen.getByRole("radio", { name: /剪映草稿/ }));
    const path = screen.getByRole("textbox", { name: "草稿目录路径" });
    expect(path).toHaveValue("");
    fireEvent.change(path, { target: { value: "/drafts" } });
    const download = await screen.findByRole("button", { name: "下载" });
    await waitFor(() => expect(download).toBeEnabled());
    await userEvent.click(download);
    const frame = document.querySelector("iframe");
    expect(frame).toBeInTheDocument();
    const url = new URL(frame!.src);
    expect(url.pathname).toMatch(/jianying-draft\/download$/);
    expect(url.searchParams.get("draft_path")).toBe("/drafts");
    expect(url.searchParams.get("jianying_version")).toBe("6");
  });

  it("重新打开时接回同一产物的在途任务，不重复提交", async () => {
    vi.spyOn(API, "getFinalCutStatus").mockResolvedValue(finalCut());
    const submit = vi.spyOn(API, "renderFinalCut");
    vi.spyOn(API, "getTask").mockResolvedValue(task("running", { task_id: "task-9" }));
    const payload = { revision: 1, timeline_id: "tl-1", narration: "without_narration", subtitles: "burned_subtitles" };
    vi.mocked(API.listTasks).mockImplementation(async ({ resourceId } = {}) => {
      const items =
        resourceId !== "tl-1.without_narration.burned_subtitles"
          ? [task("running", { task_id: "task-other", payload: { ...payload, timeline_id: "tl-2" } })]
          : [task("queued", { task_id: "task-9", payload })];
      return { items, total: items.length, page: 1, page_size: 50 };
    });

    renderDialog();

    expect(await screen.findByText("正在渲染成片…")).toBeInTheDocument();
    expect(API.getTask).toHaveBeenCalledWith("task-9");
    expect(API.getTask).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("button", { name: "渲染成片" })).toBeDisabled();
    expect(submit).not.toHaveBeenCalled();
  });

  it("渲染冲突时显示未提交并等待原任务，不重复入队", async () => {
    vi.spyOn(API, "getFinalCutStatus").mockResolvedValue(finalCut());
    const submit = vi.spyOn(API, "renderFinalCut").mockResolvedValue({
      task_id: null, deduped: false, artifact_path: finalCut().artifact_path,
      generation_batch: { members: [{
        receipt: "conflict",
        problem: {
          code: "generation_active_task_conflict", action: "wait_for_task",
          detail: "已有其他任务，本次未提交。请等任务结束后再试。", params: { task_id: "original" },
        },
      }] },
    });
    const poll = createDeferred<TaskItem>();
    const getTask = vi.spyOn(API, "getTask").mockReturnValue(poll.promise);

    renderDialog();
    const button = await screen.findByRole("button", { name: "渲染成片" });
    await userEvent.click(button);

    expect(getTask).toHaveBeenCalledWith("original");
    expect(await screen.findByText(/无法提交：已有其他任务，本次未提交/)).toBeInTheDocument();
    expect(screen.queryByText("正在渲染成片…")).not.toBeInTheDocument();
    expect(button).toBeDisabled();
    expect(submit).toHaveBeenCalledTimes(1);

    await act(async () => poll.resolve(task("succeeded", { task_id: "original" })));
    await waitFor(() => expect(button).toBeEnabled());
    expect(screen.queryByText(/无法提交：已有其他任务/)).not.toBeInTheDocument();
    expect(submit).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["2026-11-03T00:00:01Z", "polled"],
    ["2026-11-03T00:00:03Z", "listed"],
  ])("初始任务列表迟到时按更新时间保留较新的终态（列表时间 %s）", async (updatedAt, expectedId) => {
    const resource = { project_name: "demo", resource_id: "tl-1.without_narration.burned_subtitles" };
    const running = task("running", { ...resource, task_id: "polled" });
    const listed = task("failed", { ...resource, task_id: "listed", updated_at: updatedAt });
    const lookup = createDeferred<Awaited<ReturnType<typeof API.listTasks>>>();
    vi.mocked(API.listTasks).mockReturnValue(lookup.promise);
    vi.spyOn(API, "getTask").mockResolvedValue({ ...running, status: "failed", updated_at: "2026-11-03T00:00:02Z" });
    vi.spyOn(API, "getFinalCutStatus").mockResolvedValue(finalCut());
    seedTasks([running]);
    const { result } = renderHook(() => useRenderArtifact(
      "demo", "tl-1", "final_cut", "without_narration", "burned_subtitles", 1,
    ));
    await waitFor(() => expect(result.current.submitting).toBe(false));
    act(() => seedTasks([]));

    await act(async () => lookup.resolve({ items: [listed], total: 1, page: 1, page_size: 1 }));
    expect(result.current.task?.task_id).toBe(expectedId);
  });

  it("轮询失败后刷新继续跟踪，旧任务列表不能重新占用已结束的产物", async () => {
    const running = task("running");
    const status = vi.spyOn(API, "getFinalCutStatus").mockResolvedValue(finalCut());
    vi.mocked(API.listTasks).mockResolvedValue({ items: [running], total: 1, page: 1, page_size: 1 });
    const poll = vi.spyOn(API, "getTask").mockRejectedValueOnce(new Error("断线"))
      .mockResolvedValue(task("succeeded"));
    const { result, rerender } = renderHook((refresh) => useRenderArtifact(
      "demo", "tl-1", "final_cut", "without_narration", "burned_subtitles", 1, refresh,
    ), { initialProps: 0 });
    await waitFor(() => expect(result.current.loadError).toBe("断线"));
    expect(result.current.submitting).toBe(true);
    status.mockResolvedValue(finalCut({ status: "current", version: 2 }));
    rerender(1);
    await waitFor(() => expect(result.current.task?.status).toBe("succeeded"));
    rerender(2);
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current).toMatchObject({ submitting: false, loadError: null, artifact: { version: 2 } });
    expect(poll).toHaveBeenCalledTimes(2);
  });

  it("提交被入队前检查拒绝时显示原因", async () => {
    vi.spyOn(API, "getFinalCutStatus").mockResolvedValue(finalCut());
    vi.spyOn(API, "renderFinalCut").mockRejectedValue(new Error("E1S03 还没有可用视频"));

    renderDialog();
    await userEvent.click(await screen.findByRole("button", { name: "渲染成片" }));

    expect(await screen.findByText("无法提交：E1S03 还没有可用视频")).toBeInTheDocument();
  });

  it("不烧入字幕的成片是另一份产物，按所选版本读取现状并提交", async () => {
    const status = vi
      .spyOn(API, "getFinalCutStatus")
      .mockImplementation(async (_project, _timeline, { subtitles } = {}) =>
        subtitles === "no_subtitles"
          ? finalCut({ subtitles, status: "current", version: 1, download_url: "/api/v1/files/demo/b.mp4?v=1" })
          : finalCut(),
      );
    const submit = vi
      .spyOn(API, "renderFinalCut")
      .mockResolvedValue({ task_id: "task-1", deduped: false, artifact_path: "a" });
    vi.spyOn(API, "getTask").mockResolvedValue(task("running"));

    renderDialog();
    await waitFor(() => expect(screen.getByRole("button", { name: "渲染成片" })).toBeEnabled());
    expect(screen.queryByText("尚未生成")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("checkbox", { name: /烧入字幕/ }));

    expect(await screen.findByText("已是最新")).toBeInTheDocument();
    expect(status).toHaveBeenLastCalledWith("demo", "tl-1", expect.objectContaining({ subtitles: "no_subtitles" }));
    await userEvent.click(screen.getByRole("button", { name: "重新渲染" }));
    expect(submit).toHaveBeenCalledWith("demo", "tl-1", { revision: 1, narration: "without_narration", subtitles: "no_subtitles" });
  });

  it("素材缺失在不带旁白时也会阻断成片", async () => {
    vi.spyOn(API, "getFinalCutStatus").mockResolvedValue(finalCut());
    renderDialog({ issues: [{ code: "material_missing", severity: "blocking", applies_to: "all", clip_ids: ["c1"], unit_id: null, params: {} }] });
    expect(await screen.findByRole("button", { name: "渲染成片" })).toBeDisabled();
    expect(screen.getByText("开场 的素材缺失，请重新绑定或移除")).toBeInTheDocument();
  });

  it("不阻断的警告随所选格式和选项列出，不妨碍导出", async () => {
    vi.spyOn(API, "getFinalCutStatus").mockResolvedValue(finalCut());
    renderDialog({ issues: [NARRATION_OVERRUN, MISSING_GLYPHS], narrationAvailable: true });

    expect(await screen.findByRole("heading", { name: "导出前请留意（2）" })).toBeInTheDocument();
    expect(screen.getByText("开场：旁白超出时间线末尾 1.5s")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("button", { name: "渲染成片" })).toBeEnabled());

    await userEvent.click(screen.getByRole("radio", { name: "不带旁白" }));
    expect(screen.queryByText(/旁白超出时间线末尾/)).not.toBeInTheDocument();
    expect(screen.getByText(/字幕字体缺少「𰻞」/)).toBeInTheDocument();

    await userEvent.click(screen.getByRole("checkbox", { name: /烧入字幕/ }));
    expect(screen.queryByRole("heading", { name: /导出前请留意/ })).not.toBeInTheDocument();
  });

  it("预演缺音频素材时阻断并列出是哪段音频", async () => {
    vi.spyOn(API, "getFinalCutStatus").mockResolvedValue(finalCut());
    vi.spyOn(API, "getStoryboardExportStatus").mockResolvedValue({
      episode: 1, timeline_id: "tl-1", status: "missing", missing: [], artifact_path: "animatic.mp4",
      revision: null, version: null, rendered_at: null,
    });
    renderDialog({ issues: [{ ...MISSING_GLYPHS, code: "material_missing", severity: "blocking", params: { material_id: "mat-1" } }] });

    await userEvent.click(await screen.findByRole("radio", { name: /预演/ }));

    expect(await screen.findByText(/有 1 个问题阻断出片/)).toBeInTheDocument();
    expect(screen.getByText("开场 的素材缺失，请重新绑定或移除")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "导出预演 MP4" })).toBeDisabled();
  });

  it("TTS 配音项目默认带旁白，缺旁白配音只阻断带旁白版本", async () => {
    vi.spyOn(API, "getFinalCutStatus").mockResolvedValue(finalCut());
    vi.spyOn(API, "getJianyingDraftStatus").mockResolvedValue(draft());

    renderDialog({ issues: [NARRATION_MISSING], narrationAvailable: true });

    expect(within(screen.getByRole("radiogroup", { name: "旁白版本" })).getByRole("radio", { name: "带旁白" })).toBeChecked();
    expect(await screen.findByRole("button", { name: "渲染成片" })).toBeDisabled();
    expect(screen.getByText("当前剪辑时间线有 1 个问题阻断出片，涉及 分镜 3，处理后才能出片")).toBeInTheDocument();
    expect(API.getFinalCutStatus).toHaveBeenCalledWith(
      "demo",
      "tl-1",
      expect.objectContaining({ narration: "with_narration", subtitles: "burned_subtitles" }),
    );

    await userEvent.click(screen.getByRole("radio", { name: "不带旁白" }));
    expect(await screen.findByRole("button", { name: "渲染成片" })).toBeEnabled();
    await userEvent.click(screen.getByRole("radio", { name: /剪映草稿/ }));
    expect(screen.getByRole("radio", { name: "不带旁白" })).toBeChecked();
    expect(API.getJianyingDraftStatus).toHaveBeenCalledWith(
      "demo",
      "tl-1",
      expect.objectContaining({ narration: "without_narration" }),
    );
  });
});

describe("Studio 导出", () => {
  const info = { id: "tl-1", name: "初剪", episode: 1 };
  const readout: EditTimelineReadout = {
    timeline: info, schema_version: 3, revision: 1, latest_revision: 1, duration: 0, clips: [], audio_clips: [], issues: [],
  };
  const location = { project: "demo", episode: 1, stage: "edit", selection: { kind: "timeline", timeline_id: info.id } };
  const open = async (studio: Partial<StudioContextValue> = {}) => {
    const { result } = renderHook(useEditSession, {
      wrapper: ({ children }) => (
        <StudioContext.Provider value={{ location, ...studio } as StudioContextValue}>
          <EditSessionProvider episode={1}>{children}<StudioExport /></EditSessionProvider>
        </StudioContext.Provider>
      ),
    });
    const button = screen.getByRole("button", { name: "导出" });
    await waitFor(() => expect(button).toBeEnabled());
    await userEvent.click(button);
    return result;
  };

  beforeEach(() => {
    useStudioStore.setState({ viewState: {} });
    useProjectsStore.setState({
      currentProjectName: "demo",
      currentProjectData: { title: "Demo", style: "", content_mode: "narration", characters: {}, episodes: [] },
      projectSnapshotRevisions: { demo: 1 },
    });
    useAppStore.setState({ entityRevisions: {} });
    vi.spyOn(API, "listEditTimelines").mockResolvedValue({ timelines: [{ ...info, revision: 1 } as EditTimelineSummary] });
    vi.spyOn(API, "getEditTimeline").mockResolvedValue(readout);
    vi.spyOn(API, "getEditTimelinePreviewMedia").mockResolvedValue({ revision: 1 } as EditTimelinePreviewMedia);
    vi.spyOn(API, "getFinalCutStatus").mockResolvedValue(finalCut());
    vi.spyOn(API, "listTasks").mockResolvedValue({ items: [], total: 0, page: 1, page_size: 1 });
    vi.spyOn(API, "getStoryboardExportStatus").mockResolvedValue({
      episode: 1, timeline_id: info.id, status: "missing", missing: [], artifact_path: "storyboard.pdf",
      revision: null, version: null, rendered_at: null,
    });
  });
  afterEach(() => {
    vi.restoreAllMocks();
    useStudioStore.setState({ viewState: {} });
    useProjectsStore.setState({ currentProjectName: null, currentProjectData: null, projectSnapshotRevisions: {} });
    useAppStore.setState({ entityRevisions: {} });
  });

  it("重复片段只询价一次，显示实际排程和逐镜报价，复核中关闭不提交", async () => {
    const clips = [
      { id: "c1", status: "ready", unit_id: "E1S02", start: 0 },
      { id: "c2", status: "video_missing", unit_id: "E1S01", start: 1 },
      { id: "c3", status: "video_missing", unit_id: "E1S01", start: 2 },
      { id: "c4", status: "unit_deleted", unit_id: "E1S03", start: 3 },
    ];
    const timeline = { ...readout, clips } as EditTimelineReadout;
    vi.mocked(API.getEditTimeline).mockResolvedValue(timeline);
    vi.mocked(API.getEditTimelinePreviewMedia).mockResolvedValue({
      revision: 1, schedule: { clips: [
        { clip_id: "c1", is_image: false, video_path: "shot.mp4" },
        { clip_id: "c2", is_image: true, video_path: "board.jpg" },
        { clip_id: "c3", is_image: true, video_path: "board.jpg" },
      ] },
    } as EditTimelinePreviewMedia);
    const estimate = vi.spyOn(API, "estimateGeneration").mockResolvedValue({
      targets: [{ unit_id: "E1S01", estimated_cost: { USD: 1.25 } }], skipped: [], unpriced_count: 0, estimated_cost: { USD: 1.25 },
    });
    const submit = vi.spyOn(API, "submitGeneration");
    const render = vi.spyOn(API, "renderFinalCut");
    await open();
    const summary = await screen.findByTestId("edit-composition");
    expect(summary).toHaveTextContent(/视频\s*1/);
    expect(summary).toHaveTextContent(/分镜图\s*2/);
    expect(summary).toHaveTextContent(/占位\s*1/);
    expect(await screen.findByText(/缺口 3 段 · 缺视频 1 镜 · 可生成 1 镜/)).toBeVisible();
    expect(within(screen.getByRole("radiogroup", { name: "交付物" })).getAllByRole("radio")).toHaveLength(5);
    const deleted = screen.getByText("E1S03 · 0:03").closest("li")!;
    expect(deleted).toHaveTextContent("镜头已删除");
    expect(within(deleted).getAllByRole("button")).toHaveLength(1);
    const quotes = screen.getAllByRole("listitem").filter((row) => row.textContent?.includes("1.25"));
    expect(quotes).toHaveLength(1);
    expect(quotes[0]).toHaveTextContent("E1S01");
    expect(estimate).toHaveBeenCalledTimes(1);
    expect(estimate).toHaveBeenCalledWith("demo", expect.objectContaining({ unit_ids: ["E1S01"] }), expect.anything());
    expect(submit).not.toHaveBeenCalled();
    expect(render).not.toHaveBeenCalled();

    const pending = createDeferred<EditTimelineReadout>();
    vi.mocked(API.getEditTimeline).mockReturnValueOnce(pending.promise);
    const generate = screen.getByRole("button", { name: /生成 1 镜/ });
    await userEvent.click(generate);
    expect(generate).toBeDisabled();
    // jsdom 缺少动画 API，补齐后弹窗才能像浏览器一样等到下一帧再卸载。
    screen.getByRole("dialog").getAnimations = () => [];
    fireEvent.click(screen.getByRole("button", { name: "关闭" }));
    await act(async () => pending.resolve(timeline));
    expect(submit).not.toHaveBeenCalled();
  });

  it("点击警告关闭弹窗并选中对应片段", async () => {
    vi.mocked(API.getEditTimeline).mockResolvedValue({
      ...readout, clips: [{ id: "c1", status: "ready", unit_id: "E1S01", start: 0 }],
      issues: [{ ...MISSING_GLYPHS }],
    } as unknown as EditTimelineReadout);
    const go = vi.fn();
    await open({ go });
    await userEvent.click(await screen.findByRole("button", { name: /字幕字体缺少/ }));
    expect(useStudioStore.getState().viewState.export).toBeNull();
    expect(go).toHaveBeenCalledWith(
      expect.objectContaining({ selection: { kind: "clip", timeline_id: "tl-1", clip_id: "c1" } }), { replace: true },
    );
  });

  it("准备下载时点击问题不关闭弹窗，下载照常进行", async () => {
    vi.mocked(API.getEditTimeline).mockResolvedValue({
      ...readout, clips: [{ id: "c1", status: "ready", unit_id: "E1S01", start: 0 }], issues: [MISSING_GLYPHS],
    } as unknown as EditTimelineReadout);
    vi.mocked(API.getFinalCutStatus).mockResolvedValue(finalCut({ status: "current", version: 1 }));
    const token = createDeferred<Awaited<ReturnType<typeof API.requestRenderToken>>>();
    vi.spyOn(API, "requestRenderToken").mockReturnValue(token.promise);
    await open();
    await userEvent.click(await screen.findByRole("button", { name: "下载" }));
    await userEvent.click(screen.getByRole("button", { name: /字幕字体缺少/ }));
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    token.resolve({ download_token: "fake", expires_in: 30 });
    await waitFor(() => expect(document.querySelector("iframe")).not.toBeNull());
  });

  it("409 保留整批操作，读到最新修订后才允许重做，放弃前禁止导出", async () => {
    const session = await open();
    const edit = vi.spyOn(API, "editTimeline").mockRejectedValue(new ApiRequestError("conflict", {
      code: "revision_conflict", latest_revision: 2,
    }, 409));
    const operations = [{ op: "set_hold" as const, clip: "c1", hold: 1 }, { op: "set_volume" as const, clip: "c1", volume: 0.5 }];
    await act(async () => { await session.current.commit("test", operations); });
    expect(session.current.draft).toMatchObject({ base: 1, latest: 2, operations, reason: "conflict" });
    expect(session.current.canRedo).toBe(false);
    vi.mocked(API.listEditTimelines).mockResolvedValue({ timelines: [{ ...info, revision: 2 } as EditTimelineSummary] });
    vi.mocked(API.getEditTimeline).mockResolvedValue({ ...readout, revision: 2, latest_revision: 2 });
    vi.mocked(API.getEditTimelinePreviewMedia).mockResolvedValue({ revision: 2 } as EditTimelinePreviewMedia);
    act(() => session.current.reload());
    await waitFor(() => expect(session.current.canRedo).toBe(true));
    expect(session.current.exportRevision).toBeNull();
    expect(edit).toHaveBeenCalledTimes(1);
    act(() => session.current.discardDraft());
    expect(session.current.exportRevision).toBe(2);
  });

  it("弹窗读取失败后随项目刷新恢复，修订不符时停止提交", async () => {
    vi.mocked(API.getEditTimeline).mockResolvedValueOnce(readout).mockRejectedValueOnce(new Error("网络断开"));
    await open();
    expect(await screen.findByText("网络断开")).toBeInTheDocument();
    act(() => useProjectsStore.setState({ projectSnapshotRevisions: { demo: 2 } }));
    const button = await screen.findByRole("button", { name: "渲染成片" });
    await waitFor(() => expect(button).toBeEnabled());
    vi.mocked(API.getEditTimeline).mockResolvedValue({ ...readout, revision: 2, latest_revision: 2 });
    act(() => useProjectsStore.setState({ projectSnapshotRevisions: { demo: 3 } }));
    expect(button).toBeDisabled();
    expect(await screen.findByText("剪辑已变更，请重新打开导出。")).toBeInTheDocument();
    expect(button).toBeDisabled();
  });

  it("同集后台刷新期间保留所选格式，读回一致后才可导出", async () => {
    await open();
    await userEvent.click(await screen.findByRole("radio", { name: /分镜表 PDF/ }));
    const button = await screen.findByRole("button", { name: "导出分镜表 PDF" });
    await waitFor(() => expect(button).toBeEnabled());
    const reload = createDeferred<{ timelines: EditTimelineSummary[] }>();
    vi.mocked(API.listEditTimelines).mockReturnValueOnce(reload.promise);
    act(() => useAppStore.setState({ entityRevisions: { [buildEntityRevisionKey("episode", "1")]: 1 } }));
    expect(screen.getByRole("radio", { name: /分镜表 PDF/ })).toBeChecked();
    expect(button).toBeDisabled();
    reload.resolve({ timelines: [{ ...info, revision: 1 } as EditTimelineSummary] });
    await waitFor(() => expect(button).toBeEnabled());
    expect(screen.getByRole("radio", { name: /分镜表 PDF/ })).toBeChecked();
  });

  it("其他修订在途时禁用同一产物，结束后重读，不报本次成功", async () => {
    const running = task("running", { payload: { revision: 2 }, project_name: "demo", resource_id: "tl-1.without_narration.burned_subtitles" });
    vi.mocked(API.listTasks).mockResolvedValueOnce({ items: [running], total: 1, page: 1, page_size: 1 });
    const poll = createDeferred<TaskItem>();
    vi.spyOn(API, "getTask").mockReturnValue(poll.promise);
    await open();
    const button = await screen.findByRole("button", { name: "渲染成片" });
    await waitFor(() => expect(button).toBeDisabled());
    expect(await screen.findByText(/正在导出这条剪辑的其他修订/)).toBeInTheDocument();
    act(() => useProjectsStore.setState({ projectSnapshotRevisions: { demo: 2 } }));
    await waitFor(() => expect(API.getFinalCutStatus).toHaveBeenCalledTimes(2));
    expect(button).toBeDisabled();
    vi.mocked(API.getFinalCutStatus).mockResolvedValue(finalCut({ status: "stale", version: 2 }));
    poll.resolve({ ...running, status: "succeeded" });
    expect(await screen.findByText("已落后于剪辑时间线")).toBeInTheDocument();
    expect(screen.queryByText("已完成，可以下载")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "重新渲染" })).toBeEnabled();
  });

  it("产物读取重试只清除自己的错误，任务查询失败时禁止提交", async () => {
    vi.mocked(API.getFinalCutStatus).mockRejectedValueOnce(new Error("产物不可读"));
    await open();
    expect(await screen.findByText(/产物不可读/)).toBeInTheDocument();
    vi.mocked(API.listTasks).mockRejectedValueOnce(new Error("任务不可读"));
    act(() => useProjectsStore.setState({ projectSnapshotRevisions: { demo: 2 } }));
    expect(await screen.findByText(/任务不可读/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "渲染成片" })).toBeDisabled();
    act(() => useProjectsStore.setState({ projectSnapshotRevisions: { demo: 3 } }));
    await waitFor(() => expect(screen.getByRole("button", { name: "渲染成片" })).toBeEnabled());
  });

  it("取令牌时项目刷新仍下载所选旧分镜的修订和版本，换版后在弹窗提示失败", async () => {
    vi.mocked(API.getStoryboardExportStatus).mockImplementation(async () => ({
      episode: 1, timeline_id: info.id, status: "stale", missing: [], artifact_path: "storyboard.pdf",
      revision: 2, version: 7, rendered_at: null,
    }));
    const token = createDeferred<Awaited<ReturnType<typeof API.requestRenderToken>>>();
    vi.spyOn(API, "requestRenderToken").mockReturnValue(token.promise);
    await open();
    await userEvent.click(await screen.findByRole("radio", { name: /分镜表 PDF/ }));
    expect(await screen.findByText(/此文件来自剪辑 v2/)).toBeInTheDocument();
    expect(screen.queryByText("已是最新")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "下载旧文件" }));
    expect(screen.getByRole("button", { name: "导出分镜表 PDF" })).toBeDisabled();
    act(() => useProjectsStore.setState({ projectSnapshotRevisions: { demo: 2 } }));
    expect(await screen.findByText(/此文件来自剪辑 v2/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "下载旧文件" })).toBeDisabled();
    token.resolve({ download_token: "fake", expires_in: 30 });
    const frame = await waitFor(() => {
      const frames = document.querySelectorAll("iframe");
      expect(frames).toHaveLength(1);
      return frames[0];
    });
    const url = new URL(frame.src);
    expect(url.pathname).toBe("/api/v1/projects/demo/edit-timelines/tl-1/storyboards/pdf/download");
    expect(API.requestRenderToken).toHaveBeenCalledWith("demo", "tl-1", { kind: "pdf", version: 7, revision: 2 });
    expect(url.searchParams.get("revision")).toBe("2");
    expect(url.searchParams.get("version")).toBe("7");

    // 浏览器原生接收附件时不加载文档，404 响应才会触发 load。
    fireEvent.load(frame);
    expect(within(screen.getByRole("dialog")).getByText(/请重新打开导出并核对文件版本/)).toBeInTheDocument();
    expect(frame).not.toBeInTheDocument();
  });

  it.each(["换版", "被占用"])("取令牌时成片%s，停止下载并提示重新核对版本", async (change) => {
    vi.mocked(API.getFinalCutStatus).mockResolvedValue(finalCut({ status: "current", version: 1 }));
    const token = createDeferred<Awaited<ReturnType<typeof API.requestRenderToken>>>();
    vi.spyOn(API, "requestRenderToken").mockReturnValue(token.promise);
    await open();
    await userEvent.click(await screen.findByRole("button", { name: "下载" }));
    if (change === "换版") {
      vi.mocked(API.getFinalCutStatus).mockResolvedValue(finalCut({ status: "current", version: 2 }));
    } else {
      const running = task("running", { payload: { revision: 1 } });
      vi.mocked(API.listTasks).mockResolvedValue({ items: [running], total: 1, page: 1, page_size: 1 });
      vi.spyOn(API, "getTask").mockResolvedValue(running);
    }
    act(() => useProjectsStore.setState({ projectSnapshotRevisions: { demo: 2 } }));
    expect(await screen.findByText(change === "换版" ? "第 2 版" : "正在渲染成片…")).toBeInTheDocument();
    token.resolve({ download_token: "fake", expires_in: 30 });
    expect(await screen.findByText(/请重新打开导出并核对文件版本/)).toBeInTheDocument();
    expect(document.querySelector("iframe")).toBeNull();
  });

  it("点击后重读到另一修订时不提交旧导出", async () => {
    const submit = vi.spyOn(API, "exportStoryboards");
    await open();
    await userEvent.click(await screen.findByRole("radio", { name: /分镜表 PDF/ }));
    const button = await screen.findByRole("button", { name: "导出分镜表 PDF" });
    await waitFor(() => expect(button).toBeEnabled());
    vi.mocked(API.getEditTimeline).mockResolvedValue({ ...readout, revision: 2, latest_revision: 2 });
    await userEvent.click(button);
    expect(await screen.findByText("剪辑已变更，请重新打开导出。")).toBeInTheDocument();
    expect(submit).not.toHaveBeenCalled();
  });
  it("提交复核期间出现未保存输入，即使复核仍返回原修订也不能提交", async () => {
    const submit = vi.spyOn(API, "renderFinalCut");
    const session = await open();
    const button = await screen.findByRole("button", { name: "渲染成片" });
    await waitFor(() => expect(button).toBeEnabled());
    const pending = createDeferred<EditTimelineReadout>();
    vi.mocked(API.getEditTimeline).mockReturnValueOnce(pending.promise);
    await userEvent.click(button);
    expect(button).toBeDisabled();
    act(() => session.current.setNumericInput({ field: "volume", text: "0.5", readout, change: null }));
    await act(async () => pending.resolve(readout));
    expect(button).toBeDisabled();
    expect(submit).not.toHaveBeenCalled();
  });

});
