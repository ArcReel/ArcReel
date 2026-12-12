import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { API } from "@/api";
import { projectsApi } from "@/api/projects";
import { DEMO_PROJECT_NAME } from "@/onboarding/demo-project";
import { useAppStore } from "@/stores/app-store";
import { defaultTaskStats } from "@/stores/tasks-store";
import { makeNarrationSegment, makeTask, makeWorkspaceResponse } from "@/test/factories";
import { FakeSseStream } from "@/test/fakeSseStream";
import { seedTaskState } from "@/test/task-state";
import { useStudioStore } from "./studio-store";
import { StudioWorkbench } from "./StudioWorkbench";

beforeEach(() => {
  useStudioStore.setState(useStudioStore.getInitialState(), true);
  useAppStore.setState(useAppStore.getInitialState(), true);
  vi.spyOn(projectsApi, "getPendingItems").mockResolvedValue({ pending_items: [] });
  vi.spyOn(API, "openProjectEventStream").mockImplementation(() => new FakeSseStream());
  vi.spyOn(API, "listAssistantSessions").mockResolvedValue({ sessions: [] });
  vi.spyOn(API, "getWorkspace").mockResolvedValue(makeWorkspaceResponse({
    title: "故事", content_mode: "narration", style: "", characters: {}, episodes: [],
  }));
  vi.spyOn(API, "listTasks").mockResolvedValue({ items: [], total: 0, page: 1, page_size: 200 });
  vi.spyOn(API, "getActiveTasks").mockResolvedValue({ items: [], truncated: false });
  vi.spyOn(API, "getTaskStats").mockResolvedValue({ stats: defaultTaskStats });
});

afterEach(() => {
  vi.restoreAllMocks();
  FakeSseStream.reset();
});

async function openWorkbench(path: string) {
  const router = memoryLocation({ path: `/app/studio/${path}`, record: true });
  await act(async () => {
    render(<Router hook={router.hook}><StudioWorkbench /></Router>);
  });
  return router;
}

it("只通知当前项目新增的失败，演示项目不接收任务通知", async () => {
  const router = await openWorkbench("live");
  const task = makeTask({ project_name: "live", task_type: "character", resource_id: "Alice", status: "failed" });
  act(() => seedTaskState({ connected: true, tasks: [task, { ...task, task_id: "t2", project_name: "other" }] }));
  expect(screen.getByRole("button", { name: /工作区通知/ })).toHaveAccessibleName("工作区通知，未读 1 条");
  expect(useAppStore.getState().workspaceNotifications[0]?.target).toMatchObject({ kind: "asset", asset_id: "Alice" });

  act(() => router.navigate(`/app/studio/${DEMO_PROJECT_NAME}/episodes/1/shots`));
  const count = useAppStore.getState().workspaceNotifications.length;
  act(() => seedTaskState({ connected: true, tasks: [] }));
  act(() => seedTaskState({ tasks: [{ ...task, project_name: DEMO_PROJECT_NAME }] }));
  expect(useAppStore.getState().workspaceNotifications).toHaveLength(count);
});

it.each([false, true])("关闭 Agent 后焦点回原会话，已折叠时回组按钮（折叠 %s）", async (collapsed) => {
  vi.mocked(API.listAssistantSessions).mockResolvedValue({
    sessions: [{ id: "s1", project_name: "live", title: "拟稿", status: "idle", created_at: "", updated_at: "" }],
  });
  await openWorkbench("live");
  const group = screen.getByRole("button", { name: "Agent 会话" });
  const row = screen.getByRole("button", { name: /拟稿/ });
  fireEvent.click(row);
  if (collapsed) fireEvent.click(group);
  const close = screen.getByRole("button", { name: "关闭 Agent 面板" });
  close.focus();
  fireEvent.click(close);
  expect(collapsed ? group : row).toHaveFocus();
});

it("脚本和分镜阶段都能看到本集加载失败，重试读取绑定文件后显示镜头", async () => {
  vi.mocked(API.getWorkspace).mockResolvedValue(makeWorkspaceResponse({
    title: "故事", content_mode: "narration", style: "", characters: {},
    episodes: [
      { episode: 1, title: "开篇", script_file: "scripts/custom.json", script_status: "generated" },
      { episode: 2, title: "后续", script_file: "", script_status: "none" },
    ],
  }));
  const getScript = vi.spyOn(API, "getScript").mockRejectedValue(new Error("503"));
  await openWorkbench("live/episodes/1/script");
  const stage = screen.getByTestId("studio-stage");
  expect(stage).toHaveTextContent("本集脚本加载失败");
  fireEvent.click(screen.getByRole("button", { name: "分镜" }));
  expect(stage).toHaveTextContent("本集脚本加载失败");

  getScript.mockResolvedValue({
    script: {
      episode: 1, title: "开篇", content_mode: "narration", novel: { title: "故事", chapter: "1" },
      segments: [makeNarrationSegment()],
    },
    revision: "r1",
  });
  fireEvent.click(screen.getByRole("button", { name: "重试" }));
  expect(stage).toHaveTextContent("正在加载本集脚本");
  expect(await screen.findByRole("button", { name: /^E1S01/ })).toBeInTheDocument();
  expect(getScript).toHaveBeenLastCalledWith("live", "custom.json", expect.anything());
  fireEvent.click(screen.getByRole("button", { name: /^第 2 集/ }));
  expect(stage).toHaveTextContent("本集还没有脚本");
});
