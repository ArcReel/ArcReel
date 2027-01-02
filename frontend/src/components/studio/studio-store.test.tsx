import { createDeferred } from "@/test/deferred";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { episodesApi } from "@/api/episodes";
import { makeNarrationSegment } from "@/test/factories";
import { useAssistantStore } from "@/stores/assistant-store";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import type { EpisodeScript } from "@/types";
import { StudioWorkbench } from "./StudioWorkbench";
import { useStudioScrollMemory, useStudioStore } from "./studio-store";

const PROJECT = "night";
const script = {
  episode: 1, title: "开篇", content_mode: "narration", novel: { title: "故事", chapter: "1" },
  segments: [1, 2, 3].map((id) => makeNarrationSegment({ segment_id: `E1S${id}` })),
} satisfies EpisodeScript;

vi.mock("@/hooks/useWorkspaceProjection", () => ({ useWorkspaceProjection: () => {} }));

function ShotList() {
  const ref = useStudioScrollMemory<HTMLDivElement>("shots.list");
  return <div ref={ref} data-testid="list" />;
}

// jsdom 不做布局，补上 scrollTo 以验证实际恢复到哪个容器。
const originalScrollTo = HTMLElement.prototype.scrollTo;
const scrollTo = vi.fn(function (this: HTMLElement, { top, left }: ScrollToOptions) {
  this.scrollTop = top ?? 0;
  this.scrollLeft = left ?? 0;
});
beforeEach(() => {
  scrollTo.mockClear();
  HTMLElement.prototype.scrollTo = scrollTo as unknown as typeof HTMLElement.prototype.scrollTo;
});
afterEach(() => {
  HTMLElement.prototype.scrollTo = originalScrollTo;
});

it("移动面板互斥，检查器的两个入口同步，换项目后全部收起", () => {
  const { enterProject, setInspectorDrawerOpen, setMobileOverlay } = useStudioStore.getState();
  enterProject("demo");
  setMobileOverlay("inspector");
  expect(useStudioStore.getState().inspectorDrawerOpen).toBe(true);
  for (const overlay of ["sidebar", "bin", "none"] as const) {
    setMobileOverlay(overlay);
    expect(useStudioStore.getState().inspectorDrawerOpen).toBe(false);
    setInspectorDrawerOpen(false);
    expect(useStudioStore.getState().mobileOverlay).toBe(overlay);
    setInspectorDrawerOpen(true);
    expect(useStudioStore.getState().mobileOverlay).toBe("inspector");
  }
  setInspectorDrawerOpen(false);
  expect(useStudioStore.getState().mobileOverlay).toBe("none");
  setMobileOverlay("inspector");
  enterProject(null);
  expect(useStudioStore.getState()).toMatchObject({ mobileOverlay: "none", inspectorDrawerOpen: false });
});

describe("返回原处恢复滚动位置", () => {
  it("定位离开后列表卸载，返回时重新挂载的列表回到原位置", () => {
    useStudioStore.getState().enterProject("demo");
    const origin = render(<ShotList />);
    origin.getByTestId("list").scrollTop = 640;
    act(() => useStudioStore.getState().pushReturnPoint("/app/studio/demo/episodes/1/shots"));
    origin.unmount();

    act(() => {
      useStudioStore.getState().popReturnPoint();
    });
    render(<ShotList />);

    expect(scrollTo).toHaveBeenCalledExactlyOnceWith({ top: 640, left: 0 });
    expect(useStudioStore.getState().pendingScroll).toEqual({});
  });

  it("定位后列表仍在原处时，返回也恢复滚动位置", () => {
    useStudioStore.getState().enterProject("demo");
    const view = render(<ShotList />);
    const list = view.getByTestId("list");
    list.scrollTop = 320;
    act(() => useStudioStore.getState().pushReturnPoint("/app/studio/demo/episodes/1/shots"));
    list.scrollTop = 0;

    act(() => {
      useStudioStore.getState().popReturnPoint();
    });

    expect(scrollTo).toHaveBeenCalledExactlyOnceWith({ top: 320, left: 0 });
  });
});

async function renderWorkbench(path: string) {
  useProjectsStore.getState().setCurrentProject(PROJECT, {
    title: "故事", content_mode: "narration", style: "",
    characters: { 爱丽丝: { description: "女孩" } },
    episodes: [
      { episode: 1, title: "开篇", script_file: "E1.json", script_status: "generated" },
      { episode: 2, title: "后续", script_file: "", script_status: "none" },
    ],
  }, { "E1.json": script });
  vi.spyOn(episodesApi, "getScript").mockResolvedValue({ script, revision: 1 });
  const router = memoryLocation({ path: `/app/studio/${PROJECT}/${path}`, record: true });
  render(
    <Router hook={router.hook}>
      <StudioWorkbench />
    </Router>,
  );
  if (path.includes("/shots") && path.includes("episodes/1/")) {
    await screen.findByTestId("shot-strip", {}, { timeout: 4000 });
  }
  if (path.includes("session=")) {
    await screen.findByRole("button", { name: "关闭 Agent 面板" }, { timeout: 4000 });
  }
  return router;
}

function topBar() {
  return within(screen.getByTestId("studio-topbar"));
}

function shotStrip() {
  return within(screen.getByTestId("shot-strip"));
}

function agentPanel() {
  return within(screen.getByTestId("studio-agent"));
}

async function openShotNotification(shotId: string) {
  act(() => {
    useAppStore.getState().pushNotification("镜头已完成", "info", {
      target: { kind: "shot", episode_id: 1, shot_id: shotId },
    });
  });
  fireEvent.click(topBar().getByRole("button", { name: /工作区通知/ }));
  return screen.findByRole("button", { name: "查看" });
}

describe("工作台定位", () => {
  beforeEach(() => {
    vi.spyOn(document.documentElement, "clientWidth", "get").mockReturnValue(1024);
  });
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("查看筛选外的镜头再返回，恢复原筛选；已删除的镜头不改变位置", async () => {
    const router = await renderWorkbench("episodes/1/shots?shot=E1S3");
    fireEvent.click(shotStrip().getByRole("button", { name: "筛选" }));
    fireEvent.change(screen.getByTestId("shot-filter-query"), { target: { value: "E1S3" } });
    fireEvent.keyDown(screen.getByTestId("shot-filter-query"), { key: "Escape" });
    fireEvent.click(await openShotNotification("E1S1"));
    expect(shotStrip().getByRole("button", { name: "E1S1", pressed: true })).toBeInTheDocument();
    fireEvent.click(topBar().getByRole("button", { name: "返回原处" }));
    fireEvent.click(shotStrip().getByRole("button", { name: "筛选" }));
    expect(screen.getByTestId("shot-filter-query")).toHaveValue("E1S3");
    fireEvent.keyDown(screen.getByTestId("shot-filter-query"), { key: "Escape" });
    act(() => useAppStore.getState().clearWorkspaceNotifications());
    fireEvent.click(await openShotNotification("E1S999"));
    expect(router.history.at(-1)).toMatch(/shot=E1S3$/);
  });

  it("普通选中和收到通知不滚动，显式查看已选镜头仍滚到该卡片且不重复入栈", async () => {
    const scroll = vi.spyOn(Element.prototype, "scrollIntoView");
    const router = await renderWorkbench("episodes/1/shots");
    const shot = shotStrip().getByRole("button", { name: /^E1S3/ });
    fireEvent.click(shot);
    const historyLength = router.history.length;
    const view = await openShotNotification("E1S3");
    expect(scroll).not.toHaveBeenCalled();
    fireEvent.click(view);
    expect(scroll.mock.contexts).toEqual([shot]);
    expect(router.history).toHaveLength(historyLength);
    expect(screen.queryByRole("button", { name: "返回原处" })).not.toBeInTheDocument();
  });

  it("跨集查看参考生视频镜头，等脚本就绪后按稳定 ID 滚动一次，刷新不再滚动", async () => {
    const scroll = vi.spyOn(Element.prototype, "scrollIntoView");
    await renderWorkbench("episodes/2/shots");
    act(() => useProjectsStore.setState({ currentScripts: {} }));
    const currentScripts = {
      "E1.json": { episode: 1, video_units: [{ unit_id: "E1U2" }, { unit_id: "E1U9" }] } as unknown as EpisodeScript,
    };
    vi.mocked(episodesApi.getScript).mockResolvedValue({ script: currentScripts["E1.json"], revision: 1 });
    const action = await openShotNotification("E1U9");
    await act(async () => fireEvent.click(action));
    expect(await screen.findByText("正在加载本集脚本")).toBeInTheDocument();
    expect(scroll).not.toHaveBeenCalled();
    act(() => useProjectsStore.setState({ currentScripts }));
    const shot = shotStrip().getByRole("button", { name: /^E1U9/, pressed: true });
    expect(scroll.mock.contexts).toEqual([shot]);
    act(() => useProjectsStore.setState({ currentScripts: {} }));
    act(() => useProjectsStore.setState({ currentScripts }));
    expect(scroll).toHaveBeenCalledTimes(1);
  });

  it("加载中切走后再回到同一镜头地址，不补做已取消的定位", async () => {
    const scroll = vi.spyOn(Element.prototype, "scrollIntoView");
    const router = await renderWorkbench("episodes/2/shots");
    const { currentScripts } = useProjectsStore.getState();
    act(() => useProjectsStore.setState({ currentScripts: {} }));
    const action = await openShotNotification("E1S3");
    await act(async () => fireEvent.click(action));
    expect(screen.getByTestId("studio-stage")).toHaveTextContent("正在加载本集脚本");
    fireEvent.click(within(screen.getByTestId("studio-episode-list")).getByRole("button", { name: /^第 2 集/ }));
    act(() => useProjectsStore.setState({ currentScripts }));
    act(() => router.navigate(`/app/studio/${PROJECT}/episodes/1/shots?shot=E1S3`));
    expect(shotStrip().getByRole("button", { name: /^E1S3/, pressed: true })).toBeInTheDocument();
    expect(scroll).not.toHaveBeenCalled();
  });

  it("返回点与当前地址相同时，返回也取消待定位的镜头并只恢复胶片条位置", async () => {
    const scroll = vi.spyOn(Element.prototype, "scrollIntoView");
    const router = await renderWorkbench("episodes/1/shots?shot=E1S3");
    screen.getByTestId("shot-strip-scroll").scrollLeft = 320;
    act(() => useStudioStore.getState().pushReturnPoint(router.history[0]));
    const { currentScripts } = useProjectsStore.getState();
    act(() => useProjectsStore.setState({ currentScripts: {} }));
    const action = await openShotNotification("E1S3");
    await act(async () => fireEvent.click(action));
    fireEvent.click(topBar().getByRole("button", { name: "返回原处" }));
    act(() => useProjectsStore.setState({ currentScripts }));
    expect(screen.getByTestId("shot-strip-scroll").scrollLeft).toBe(320);
    expect(scroll).not.toHaveBeenCalled();
  });

  it("返回时脚本尚未加载，新通知的镜头定位优先于原胶片条滚动位置", async () => {
    const scroll = vi.spyOn(Element.prototype, "scrollIntoView");
    const router = await renderWorkbench("episodes/1/shots");
    screen.getByTestId("shot-strip-scroll").scrollLeft = 320;
    act(() => useStudioStore.getState().pushReturnPoint(router.history[0]));
    const { currentScripts } = useProjectsStore.getState();
    act(() => useProjectsStore.setState({ currentScripts: {} }));
    fireEvent.click(topBar().getByRole("button", { name: "返回原处" }));
    const action = await openShotNotification("E1S3");
    await act(async () => fireEvent.click(action));
    act(() => useProjectsStore.setState({ currentScripts }));
    expect(scroll.mock.contexts).toEqual([shotStrip().getByRole("button", { name: /^E1S3/, pressed: true })]);
    expect(screen.getByTestId("shot-strip-scroll").scrollLeft).toBe(0);
  });

  it("点击通知跨集定位，返回后等原集脚本就绪再恢复选中镜头和滚动", async () => {
    const scroll = vi.spyOn(Element.prototype, "scrollIntoView");
    const router = await renderWorkbench("episodes/1/shots");
    fireEvent.click(shotStrip().getByRole("button", { name: /^E1S3/ }));
    const list = screen.getByTestId("shot-strip-scroll");
    list.scrollLeft = 320;
    act(() => {
      useAppStore.getState().pushNotification("查看第 2 集", "info", { target: { kind: "episode", episode_id: 2 } });
    });
    expect(router.history.at(-1)).toMatch(/episodes\/1\/shots\?shot=E1S3$/);
    fireEvent.click(topBar().getByRole("button", { name: /工作区通知/ }));
    fireEvent.click(await screen.findByRole("button", { name: "查看" }));
    expect(router.history.at(-1)).toMatch(/episodes\/2\/shots$/);

    const { currentScripts } = useProjectsStore.getState();
    act(() => useProjectsStore.setState({ currentScripts: {} }));
    list.scrollLeft = 0;
    fireEvent.click(topBar().getByRole("button", { name: "返回原处" }));
    expect(screen.getByTestId("studio-stage")).toHaveTextContent("正在加载本集脚本");
    expect(screen.queryByTestId("shot-strip-scroll")).not.toBeInTheDocument();

    act(() => useProjectsStore.setState({ currentScripts }));
    expect(shotStrip().getByRole("button", { name: /^E1S3/, pressed: true })).toBeInTheDocument();
    expect(screen.getByTestId("shot-strip-scroll").scrollLeft).toBe(320);
    expect(scroll).not.toHaveBeenCalled();
  });

  it("旧分集资产地址重定向到项目资产后选中角色，检查器保留造型规范键", async () => {
    const router = await renderWorkbench("episodes/1/assets?asset=" + encodeURIComponent("character:爱丽丝/礼服%20蓝"));
    expect(router.history.at(-1)).toContain("/assets?");
    expect(await screen.findByRole("button", { name: "爱丽丝", pressed: true })).toBeInTheDocument();
    expect(screen.getByTestId("studio-inspector")).toHaveTextContent("爱丽丝/礼服%20蓝");
    fireEvent.click(topBar().getByRole("button", { name: "返回原处" }));
    expect(router.history.at(-1)).toContain("/episodes/1/script");
  });

  it("其他集的失败不替换本集的加载状态", async () => {
    await renderWorkbench("episodes/1/shots");
    act(() => useProjectsStore.setState((state) => ({
      currentScripts: {},
      activeEpisodeScript: {
        ...state.activeEpisodeScript, projectName: PROJECT, episode: 2, scriptFile: null, status: "error",
      },
    })));
    expect(screen.getByTestId("studio-stage")).toHaveTextContent("正在加载本集脚本");
    expect(screen.queryByRole("button", { name: "重试" })).not.toBeInTheDocument();
  });

  it("从分镜切到尚未写稿的集，结束加载并提示本集没有脚本", async () => {
    await renderWorkbench("episodes/1/shots");
    fireEvent.click(within(screen.getByTestId("studio-episode-list")).getByRole("button", { name: /^第 2 集/ }));
    expect(screen.getByTestId("studio-stage")).toHaveTextContent("本集还没有脚本");
  });
});

describe("工作台抽屉", () => {
  beforeEach(() => {
    vi.spyOn(document.documentElement, "clientWidth", "get").mockReturnValue(1179);
  });
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it.each(["关闭检查器", /工作区通知/])("焦点在 %s 时，Escape 关闭检查器并保留会话和审批", async (name) => {
    const router = await renderWorkbench("episodes/1/shots?session=s1&approval=a1");
    fireEvent.click(topBar().getByRole("button", { name: "打开检查器" }));
    const target = screen.getByRole("button", { name });
    target.focus();
    fireEvent.keyDown(target, { key: "Escape" });
    expect(screen.queryByRole("complementary", { name: "检查器" })).not.toBeInTheDocument();
    expect(screen.getByTestId("studio-agent")).toBeInTheDocument();
    expect(router.history.at(-1)).toMatch(/session=s1&approval=a1$/);
  });

  it.each([
    ["delegate_task", { title: "检查光线", task: "检查视频" }, "检查光线"],
    ["mcp__arcreel__delegate_task", { task: "检查视频" }, "检查视频"],
  ] as const)("在 %s 收到子消息前进入详情并取消任务", async (name, input, label) => {
    await renderWorkbench("episodes/2/shots?session=s1");
    const store = useAssistantStore.getState();
    act(() => {
      store.setCurrentSessionId("s1");
      store.setEntries([{ seq: 1, type: "assistant", content: [{
        type: "tool_use", id: "call", name, input: { ...input, target: { engine_kind: "codex", model: "gpt-test" } },
      }] }]);
    });
    const row = agentPanel().getByRole("button", { name: new RegExp(label) });
    expect(row).toHaveTextContent("codex · gpt-test");
    expect(screen.queryByRole("button", { name: /取消任务/ })).not.toBeInTheDocument();
    fireEvent.click(row);
    const header = within(agentPanel().getByRole("heading", { name: label }).closest("header")!);
    expect(header.getByText("codex · gpt-test")).toBeVisible();
    expect(agentPanel().getByText("子 Agent 还没有输出。")).toBeVisible();
    act(() => store.appendEntry({
      seq: 2, type: "tool_result", tool_use_id: "call",
      content: [{ type: "text", text: "Accepted" }, { type: "text", text: JSON.stringify({
        delegated_task: { task_id: "sub-42", status: "running", engine_kind: "claude_code", model: "resolved" },
      }) }],
    }));
    expect(header.getByText("claude_code · resolved")).toBeVisible();
    expect(screen.queryByText(/Accepted/)).not.toBeInTheDocument();
    const request = createDeferred<Response>();
    const fetch = vi.spyOn(globalThis, "fetch").mockReturnValueOnce(request.promise);
    if (name === "delegate_task") fireEvent.click(agentPanel().getByRole("button", { name: "返回主会话" }));
    fireEvent.click(agentPanel().getByRole("button", { name: /取消任务/ }));
    expect(fetch).toHaveBeenCalledWith(
      "/api/v1/projects/night/assistant/sessions/s1/delegated-tasks/sub-42/cancel",
      expect.objectContaining({ method: "POST" }),
    );
    if (name === "delegate_task") fireEvent.click(agentPanel().getByRole("button", { name: new RegExp(label) }));
    expect(header.getByRole("button", { name: /取消中/ })).toBeDisabled();
    await act(async () => request.resolve(Response.json({ task_id: "sub-42", status: "cancelled" })));
    expect(header.queryByRole("button", { name: /取消/ })).not.toBeInTheDocument();
    fireEvent.click(agentPanel().getByRole("button", { name: "返回主会话" }));
    expect(screen.queryByRole("button", { name: /取消/ })).not.toBeInTheDocument();
    expect(agentPanel().getByRole("button", { name: new RegExp(label) })).toHaveTextContent("已停止");
  });

  it("Escape 从子 Agent 返回父会话，保留抽屉和草稿", async () => {
    await renderWorkbench("episodes/2/shots?session=new");
    const input = () => agentPanel().getByRole("combobox", { name: "Agent 输入" });
    fireEvent.change(input(), { target: { value: "留在这里" } });
    act(() => useAssistantStore.setState({ turns: [{ type: "assistant", content: [
      { type: "tool_use", id: "child", name: "Agent", input: { description: "检查光线" }, result: "光线一致" },
    ] }] }));
    fireEvent.click(agentPanel().getByRole("button", { name: /检查光线/ }));
    expect(agentPanel().getByText("光线一致")).toBeVisible();
    expect(agentPanel().getByRole("button", { name: "返回主会话" })).toBeVisible();
    fireEvent.keyDown(document.activeElement!, { key: "Escape" });
    expect(screen.queryByText("光线一致")).not.toBeInTheDocument();
    expect(input()).toHaveValue("留在这里");
  });

  it("查看子会话期间收到审批，点击标题栏的等你确认返回主会话处理", async () => {
    await renderWorkbench("episodes/2/shots?session=s1");
    act(() => useAssistantStore.setState({ turns: [{ type: "assistant", content: [
      { type: "tool_use", id: "child", name: "Agent", input: { description: "检查光线" }, result: "光线一致" },
    ] }] }));
    fireEvent.click(agentPanel().getByRole("button", { name: /检查光线/ }));
    const header = within(agentPanel().getByRole("heading", { name: "检查光线" }).closest("header")!);
    expect(header.queryByRole("button", { name: "等你确认" })).not.toBeInTheDocument();
    act(() => useAssistantStore.getState().upsertPendingApproval({
      session_id: "s1", approval_id: "edit", category: "edit", tool_name: "Edit",
    }));
    expect(screen.getByTestId("studio-agent-subagent")).toBeVisible();
    expect(screen.queryByRole("region", { name: "待审批操作" })).not.toBeInTheDocument();
    fireEvent.click(header.getByRole("button", { name: "等你确认" }));
    expect(screen.queryByTestId("studio-agent-subagent")).not.toBeInTheDocument();
    expect(header.getByRole("status")).toHaveTextContent("等你确认");
    expect(screen.getByRole("region", { name: "待审批操作" })).toBeVisible();
  });

  it("焦点在 Agent 内时，Escape 只关闭 Agent 并清除会话和审批", async () => {
    const router = await renderWorkbench("episodes/1/shots?session=s1&approval=a1");
    fireEvent.click(topBar().getByRole("button", { name: "打开检查器" }));
    const target = screen.getByRole("button", { name: "关闭 Agent 面板" });
    target.focus();
    fireEvent.keyDown(target, { key: "Escape" });
    expect(screen.getByTestId("studio-inspector")).toBeInTheDocument();
    expect(screen.queryByTestId("studio-agent")).not.toBeInTheDocument();
    expect(router.history.at(-1)).toMatch(/\/shots\?shot=E1S1$/);
  });

  it("焦点在抽屉外时先关闭后打开的 Agent，下一次 Escape 再关闭检查器", async () => {
    const router = await renderWorkbench("episodes/1/shots");
    fireEvent.click(topBar().getByRole("button", { name: "打开检查器" }));
    act(() => router.navigate(`/app/studio/${PROJECT}/episodes/1/shots?session=s1`));
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByTestId("studio-agent")).not.toBeInTheDocument();
    expect(screen.getByTestId("studio-inspector")).toBeInTheDocument();
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByRole("complementary", { name: "检查器" })).not.toBeInTheDocument();
  });

  it("通知浮层消费 Escape 时不关闭抽屉", async () => {
    await renderWorkbench("episodes/1/shots?session=s1");
    fireEvent.click(topBar().getByRole("button", { name: "打开检查器" }));
    const target = await openShotNotification("E1S3");
    target.focus();
    fireEvent.keyDown(target, { key: "Escape" });
    expect(screen.queryByRole("button", { name: "查看" })).not.toBeInTheDocument();
    expect(screen.getByTestId("studio-agent")).toBeInTheDocument();
    expect(screen.getByTestId("studio-inspector")).toBeInTheDocument();
  });
});

it("保存栏宽偏好，切换项目保留，重置后使用阶段默认值", () => {
  const store = useStudioStore.getState();
  store.setColumnWidth("agent", 620);
  store.setColumnWidth("inspector", 270);
  store.enterProject("next");
  expect(useStudioStore.getState()).toMatchObject({ agentWidth: 520, inspectorWidth: 270 });
  expect(localStorage.getItem("arcreel_studio_agent_width")).toBe("520");
  expect(localStorage.getItem("arcreel_studio_inspector_width")).toBe("270");
  store.setColumnWidth("agent", null);
  store.setColumnWidth("inspector", null);
  expect(useStudioStore.getState()).toMatchObject({ agentWidth: null, inspectorWidth: null });
});
