import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { API } from "@/api";
import { defaultTaskStats, useTasksStore } from "@/stores/tasks-store";
import { makeTask } from "@/test/factories";
import { seedTaskState } from "@/test/task-state";
import { TaskCenterPopover } from "./TaskCenterPopover";

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  useTasksStore.setState(useTasksStore.getInitialState(), true);
});

async function open() {
  const user = userEvent.setup();
  const openFocus = vi.fn();
  const queued = makeTask({ task_id: "q", status: "queued", episode: 1, resource_id: "E1U2" });
  seedTaskState({
    connected: true,
    stats: { ...defaultTaskStats, running: 1, queued: 1 },
    tasks: [queued, makeTask({ task_id: "r", status: "running" }),
      makeTask({ task_id: "f", status: "failed", error_message: "超时" }),
      makeTask({ task_id: "s", status: "succeeded", episode: 1, resource_id: "E1U3" }),
      makeTask({ task_id: "x", project_name: "other", resource_id: "outside" })],
  });
  render(<TaskCenterPopover project="proj" rail={false} openFocus={openFocus} />);
  await user.click(screen.getByRole("button", { name: "任务" }));
  const panel = await screen.findByTestId("studio-tasks-popover");
  return { user, panel, openFocus, queued };
}

it("每秒只更新等待和运行读数，终态耗时固定，任务列表不重绘", async () => {
  vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
  vi.setSystemTime(new Date("2026-04-20T00:00:30Z"));
  const started_at = "2026-04-20T00:00:10Z";
  seedTaskState({
    connected: true,
    tasks: [
      makeTask({ task_id: "q", status: "queued", queued_at: "2026-04-20T00:00:00Z" }),
      makeTask({ task_id: "r", status: "running", started_at }),
      makeTask({ task_id: "f", status: "failed", started_at, finished_at: "2026-04-20T00:00:13Z" }),
      makeTask({ task_id: "s", status: "succeeded", started_at, finished_at: "2026-04-20T00:00:17Z" }),
    ],
  });
  const labels = new Map([["proj", "项目"]]);
  const lookup = vi.spyOn(labels, "get");
  render(<TaskCenterPopover labels={labels} />);
  await userEvent.setup().click(screen.getByTestId("lobby-tasks"));
  const panel = within(await screen.findByTestId("lobby-tasks-popover"));
  expect(panel.getByLabelText("已等待 30秒")).toHaveTextContent("30秒");
  expect(panel.getByLabelText("已运行 20秒")).toHaveTextContent("20秒");
  expect(lookup).toHaveBeenCalled();
  lookup.mockClear();

  act(() => { vi.advanceTimersByTime(1000); });
  expect(panel.getByLabelText("已等待 31秒")).toHaveTextContent("31秒");
  expect(panel.getByLabelText("已运行 21秒")).toHaveTextContent("21秒");
  expect(panel.getByLabelText("耗时 3秒")).toHaveTextContent("3秒");
  expect(panel.getByLabelText("耗时 7秒")).toHaveTextContent("7秒");
  expect(lookup).not.toHaveBeenCalled();
});

it("按项目分组，只有排队项可取消，确认后移除", async () => {
  const { panel, user, queued, openFocus } = await open();
  expect(panel).toHaveTextContent("进行中 1 · 排队 1");
  expect(panel).not.toHaveTextContent("outside");
  expect(panel).toHaveTextContent("超时");
  expect(within(panel).queryByRole("progressbar")).not.toBeInTheDocument();
  expect(within(panel).getByTitle("取消任务")).toHaveClass("size-6");
  expect(panel.querySelector("button button")).toBeNull();
  vi.spyOn(API, "cancelPreview").mockResolvedValue({ task: queued, cascaded: [] });
  const cancel = vi.spyOn(API, "cancelTask").mockResolvedValue({
    cancelled: [{ ...queued, status: "cancelled", updated_at: "2026-04-20T00:01:00Z" }], skipped_terminal: [],
  });
  await user.click(within(panel).getByRole("button", { name: "取消任务" }));
  expect(cancel).not.toHaveBeenCalled();
  expect(openFocus).not.toHaveBeenCalled();
  expect(panel).not.toHaveTextContent("已开始，无法取消");
  await user.click(await screen.findByRole("button", { name: "确认取消" }));
  expect(cancel).toHaveBeenCalledWith("q");
  await waitFor(() => expect(panel).not.toHaveTextContent("E1U2"));
});

it("全部取消限定在当前项目，已完成任务定位到镜头", async () => {
  const { panel, user, openFocus } = await open();
  vi.spyOn(API, "cancelAllPreview").mockResolvedValue({ queued_count: 1 });
  const cancel = vi.spyOn(API, "cancelAllQueued").mockResolvedValue({ cancelled_count: 1, skipped_running_count: 1 });
  await user.click(within(panel).getByRole("button", { name: "全部取消" }));
  await user.click(await screen.findByRole("button", { name: "确认取消" }));
  expect(cancel).toHaveBeenCalledWith("proj");
  await user.click(within(panel).getByRole("button", { name: "E1U3 · 参考生视频" }));
  expect(openFocus).toHaveBeenCalledWith({ kind: "shot", episode_id: 1, shot_id: "E1U3" });
});

it("全局模式下的联合图任务可按 script_file 定位到对应分集的分镜阶段", async () => {
  const user = userEvent.setup();
  const router = memoryLocation({ path: "/app", record: true });
  seedTaskState({
    connected: true,
    stats: defaultTaskStats,
    tasks: [
      makeTask({
        task_id: "g1",
        project_name: "proj",
        task_type: "grid",
        media_type: "image",
        status: "succeeded",
        resource_id: "grid_abc123",
        script_file: "scripts/episode_2_script.json",
        episode: undefined,
      }),
    ],
  });
  render(
    <Router hook={router.hook}>
      <TaskCenterPopover />
    </Router>,
  );
  await user.click(screen.getByTestId("lobby-tasks"));
  const panel = await screen.findByTestId("lobby-tasks-popover");
  await user.click(within(panel).getByRole("button", { name: /proj.*多宫格分镜/ }));
  expect(router.history.at(-1)).toBe("/app/studio/proj/episodes/2/shots");
});

it("大厅显示全局生成任务和下载重试，定位到素材库", async()=>{
  const user=userEvent.setup();
  const router=memoryLocation({path:"/app/studio",record:true});
  const task=makeTask({scope_kind:"global",project_name:"",task_type:"free_video",media_type:"video",status:"failed",error_message:"下载失败",error_code:"artifact_download_failed",provider_job_id:"job",provider_id:"p"});
  seedTaskState({connected:true,stats:defaultTaskStats,tasks:[task,makeTask({...task,task_id:"t2",status:"running"}),makeTask({...task,task_id:"t3",status:"queued"})]});
  const retry=vi.spyOn(API,"retryTaskDownload").mockRejectedValue(new Error("offline"));
  render(<Router hook={router.hook}><TaskCenterPopover /></Router>);
  await user.click(screen.getByTestId("lobby-tasks"));
  const panel=within(await screen.findByTestId("lobby-tasks-popover"));
  expect(panel.getByText("下载失败")).toHaveAttribute("title", "下载失败");
  expect(panel.getByRole("button",{name:"取消任务"})).toBeEnabled();
  await user.click(panel.getByRole("button",{name:"重试下载"}));
  expect(retry).toHaveBeenCalledWith(task.task_id);
  expect(router.history.at(-1)).toBe("/app/studio");
  await user.click(panel.getByRole("button",{name:/全局素材库.*下载失败/}));
  expect(router.history.at(-1)).toBe("/app/assets");
});

it.each(["queued", "running", "failed", "succeeded"] as const)("大厅 %s 任务整行定位到项目镜头并关闭弹层", async status => {
  const user = userEvent.setup();
  const router = memoryLocation({ path: "/app/studio", record: true });
  seedTaskState({ connected: true, tasks: [makeTask({
    task_type: "storyboard", status, episode: 1, resource_id: "E1S03",
    payload: status === "queued" ? { prompt: "雨夜的街角" } : { spec: { prompt: "雨夜的街角" } }, error_message: "请求超时",
  })] });
  render(<Router hook={router.hook}><TaskCenterPopover labels={new Map([["proj", "雾城"]])} /></Router>);
  await user.click(screen.getByTestId("lobby-tasks"));
  const row = await screen.findByRole("button", { name: /雾城.*E1S03 · 分镜图/ });
  expect(screen.getByText("雾城")).toBeVisible();
  expect(screen.getByText(status === "failed" ? "请求超时" : "雨夜的街角")).toBeVisible();
  expect(screen.queryByText(status === "failed" ? "雨夜的街角" : "请求超时")).not.toBeInTheDocument();
  expect(row).toHaveClass("after:inset-0");
  await user.click(row);
  expect(router.history.at(-1)).toBe("/app/studio/proj/episodes/1/shots?shot=E1S03");
  expect(screen.getByTestId("lobby-tasks")).toHaveAttribute("aria-expanded", "false");
});

it("opens the requested timeline from a running render using the keyboard", async () => {
  const user = userEvent.setup();
  const router = memoryLocation({ path: "/app/studio", record: true });
  seedTaskState({ connected: true, tasks: [makeTask({
    task_type: "render_final_cut", media_type: "render", status: "running", episode: 2, payload: { timeline_id: "cut2" },
  })] });
  render(<Router hook={router.hook}><TaskCenterPopover /></Router>);
  await user.click(screen.getByTestId("lobby-tasks"));
  (await screen.findByRole("button", { name: /第 2 集 · 成片渲染/ })).focus();
  await user.keyboard("{Enter}");
  expect(router.history.at(-1)).toBe("/app/studio/proj/episodes/2/edit?tl=cut2");
});
