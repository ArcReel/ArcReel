import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { API } from "@/api";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import type { EditTimelineIssueRef, EpisodeScript, FinalCutStatus, JianyingDraftStatus, TaskItem } from "@/types";
import { RenderDialog } from "./RenderDialog";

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
  return { task_id: "task-1", task_type: "render_final_cut", status, error_message: null, ...overrides } as TaskItem;
}

const NARRATION_MISSING: EditTimelineIssueRef = {
  code: "narration_missing",
  severity: "blocking",
  applies_to: "with_narration",
  unit_id: "E1S04",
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
  onClose = vi.fn(),
}: { issues?: EditTimelineIssueRef[]; narrationAvailable?: boolean; onClose?: () => void } = {}) {
  return render(
    <RenderDialog
      open
      onClose={onClose}
      projectName="demo"
      timelineId="tl-1"
      timelineName="初剪"
      issues={issues}
      narrationAvailable={narrationAvailable}
    />,
  );
}

describe("RenderDialog", () => {
  beforeEach(() => {
    localStorage.clear();
    useAppStore.setState({ toast: null });
    seedEpisodeScript();
    vi.spyOn(API, "listTasks").mockResolvedValue({ items: [], total: 0, page: 1, page_size: 50 });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("重新打开时接回同一产物的在途任务，不重复提交", async () => {
    vi.spyOn(API, "getFinalCutStatus").mockResolvedValue(finalCut());
    const submit = vi.spyOn(API, "renderFinalCut");
    vi.spyOn(API, "getTask").mockResolvedValue(task("running", { task_id: "task-9" }));
    const payload = { timeline_id: "tl-1", narration: "without_narration", subtitles: "burned_subtitles" };
    vi.mocked(API.listTasks).mockImplementation(async ({ status } = {}) => {
      const items =
        status === "running"
          ? [task("running", { task_id: "task-other", payload: { ...payload, timeline_id: "tl-2" } })]
          : [task("queued", { task_id: "task-9", payload })];
      return { items, total: items.length, page: 1, page_size: 50 };
    });

    renderDialog();

    expect(await screen.findByText("正在渲染成片…")).toBeInTheDocument();
    expect(API.listTasks).toHaveBeenCalledWith({ projectName: "demo", taskType: "render_final_cut", status: "queued" });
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
    const getTask = vi.spyOn(API, "getTask").mockResolvedValue(task("running", { task_id: "original" }));

    renderDialog();
    const button = await screen.findByRole("button", { name: "渲染成片" });
    await userEvent.click(button);

    expect(getTask).toHaveBeenCalledWith("original");
    expect(await screen.findByText(/无法提交：已有其他任务，本次未提交/)).toBeInTheDocument();
    expect(screen.queryByText("正在渲染成片…")).not.toBeInTheDocument();
    expect(button).toBeDisabled();
    expect(submit).toHaveBeenCalledTimes(1);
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
    expect(await screen.findByText("尚未生成")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("checkbox", { name: /烧入字幕/ }));

    expect(await screen.findByText("已是最新")).toBeInTheDocument();
    expect(status).toHaveBeenLastCalledWith("demo", "tl-1", expect.objectContaining({ subtitles: "no_subtitles" }));
    await userEvent.click(screen.getByRole("button", { name: "重新渲染" }));
    expect(submit).toHaveBeenCalledWith("demo", "tl-1", { narration: "without_narration", subtitles: "no_subtitles" });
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
