import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { Route, Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { API } from "@/api";
import { useAuthStore } from "@/stores/auth-store";
import { useConfigStatusStore } from "@/stores/config-status-store";
import { useOnboardingStore } from "@/stores/onboarding-store";
import { OnboardingTour } from "./OnboardingTour";
import { markSampleTourPending } from "./fresh-project";

beforeEach(() => {
  sessionStorage.clear();
  useOnboardingStore.setState(useOnboardingStore.getInitialState(), true);
  useAuthStore.setState({ isAuthenticated: true });
  useConfigStatusStore.setState({ initialized: true, availableMediaTypes: ["image"], isEmbeddedAgentConfigured: false });
  vi.spyOn(API, "getOnboardingProgress").mockResolvedValue({ sample_project: null, first_project: null, has_project: false, first_creation: false });
  vi.spyOn(API, "recordOnboardingEvent").mockResolvedValue();
});

afterEach(() => {
  vi.restoreAllMocks();
  document.body.innerHTML = "";
});

async function mount(path: string, seen: boolean) {
  vi.spyOn(API, "getOnboardingStatus").mockResolvedValue({ seen });
  const router = memoryLocation({ path, record: true });
  await act(async () => {
    render(
      <Router hook={router.hook} searchHook={router.searchHook}>
        <OnboardingTour />
        <Route path="/app/settings"><div data-onboarding="provider-gallery">供应商列表</div></Route>
        <Route path="/app/studio"><button type="button" data-onboarding="new-project">新建项目</button></Route>
      </Router>,
    );
  });
  return router;
}

const panel = () => document.querySelector<HTMLElement>(".sg-onboarding-checklist .driver-checklist-panel");

it("首次进入大厅时展开三项真实里程碑清单，已就绪的里程碑自动打勾，隐藏后记为跳过", async () => {
  const seen = vi.spyOn(API, "markOnboardingSeen").mockResolvedValue({ seen: true });
  await mount("/app/studio", false);

  await vi.waitFor(() => expect(panel()).toBeVisible());
  const items = within(panel()!).getAllByRole("listitem");
  expect(items.map((item) => item.textContent)).toEqual([
    expect.stringContaining("配置图像或视频供应商"),
    expect.stringContaining("配置创作 Agent"),
    expect.stringContaining("创建项目并开始首次创作"),
  ]);
  expect(items[0]).toHaveClass("driver-checklist-item-done");
  expect(items[1]).not.toHaveClass("driver-checklist-item-done");
  expect(API.recordOnboardingEvent).toHaveBeenCalledWith({ event: "exposed" });
  expect(API.recordOnboardingEvent).toHaveBeenCalledWith({ event: "step_completed", step: "provider" });

  act(() => useConfigStatusStore.setState({ isEmbeddedAgentConfigured: true }));
  expect(items[1]).toHaveClass("driver-checklist-item-done");

  await userEvent.click(screen.getByRole("button", { name: "隐藏引导" }));
  expect(seen).toHaveBeenCalledWith("skipped");
  expect(document.querySelector(".driver-checklist")).toBeNull();
});

it("已看过（含实机测试预置）时不自动出现任何引导", async () => {
  await mount("/app/studio", true);
  await act(async () => {});
  expect(API.getOnboardingStatus).toHaveBeenCalled();
  expect(document.querySelector(".driver-checklist")).toBeNull();
  expect(API.recordOnboardingEvent).not.toHaveBeenCalled();
});

it("从大厅点里程碑先跳到对应设置页，目标控件挂载后才开始迷你引导", async () => {
  const router = await mount("/app/studio", false);
  await vi.waitFor(() => expect(panel()).toBeVisible());

  await userEvent.click(within(panel()!).getByRole("button", { name: /配置创作 Agent/ }));
  expect(router.history.at(-1)).toBe("/app/settings?section=arcreel-agent");
  expect(document.querySelector(".driver-popover")).toBeNull();
  expect(API.recordOnboardingEvent).toHaveBeenCalledWith({ event: "step_started", step: "agent" });

  await userEvent.click(within(document.querySelector<HTMLElement>(".driver-checklist")!).getByRole("button", { name: /快速上手/ }));
  await userEvent.click(within(panel()!).getByRole("button", { name: /配置图像或视频供应商/ }));
  expect(router.history.at(-1)).toBe("/app/settings?section=providers&cap=image");
  await vi.waitFor(() => expect(document.querySelector(".driver-popover-title")).toHaveTextContent("选择内置供应商"));

  await act(async () => router.navigate("/app/settings"));
  await vi.waitFor(() => expect(document.querySelector(".driver-popover")).toBeNull());
});

it("打开示例项目进入工作台后自动启动五步互动流程导览，真实点击项目资产与分集推进", async () => {
  markSampleTourPending("arcreel-sample");
  vi.spyOn(API, "getOnboardingStatus").mockResolvedValue({ seen: false });
  const router = memoryLocation({ path: "/app/studio/arcreel-sample/episodes/1/script", record: true });
  await act(async () => {
    render(
      <Router hook={router.hook} searchHook={router.searchHook}>
        <OnboardingTour />
        <Route path="/app/studio/:project/episodes/:ep/:stage">
          <div>
            <nav data-onboarding="studio-stages">阶段</nav>
            <button type="button" data-stage="assets">项目资产</button>
            <div data-testid="studio-episode-list"><button type="button">第 1 集</button></div>
            <section data-testid="studio-sessions">创作会话</section>
          </div>
        </Route>
      </Router>,
    );
  });

  await vi.waitFor(() =>
    expect(document.querySelector(".driver-popover-title")).toHaveTextContent("创作阶段"),
  );
  const nextBtn = () => within(document.querySelector<HTMLElement>(".driver-popover")!).getByRole("button", { name: "下一步" });
  await userEvent.click(nextBtn());
  await vi.waitFor(() =>
    expect(document.querySelector(".driver-popover-title")).toHaveTextContent("项目资产"),
  );
  await userEvent.click(screen.getByRole("button", { name: "项目资产" }));
  await vi.waitFor(() =>
    expect(document.querySelector(".driver-popover-title")).toHaveTextContent("返回分集"),
  );
  await userEvent.click(screen.getByRole("button", { name: "第 1 集" }));
  await vi.waitFor(() =>
    expect(document.querySelector(".driver-popover-title")).toHaveTextContent("分镜与剪辑预览"),
  );
  await userEvent.click(nextBtn());
  await vi.waitFor(() =>
    expect(document.querySelector(".driver-popover-title")).toHaveTextContent("Agent 会话"),
  );
});

it("业务弹窗打开时收起迷你引导和清单，关闭后恢复为收起的入口", async () => {
  await mount("/app/settings?section=providers", false);
  await vi.waitFor(() => expect(document.querySelector(".driver-checklist-launcher")).toBeVisible());
  await userEvent.click(screen.getByRole("button", { name: /快速上手/ }));
  await userEvent.click(within(panel()!).getByRole("button", { name: /配置图像或视频供应商/ }));
  await vi.waitFor(() => expect(document.querySelector(".driver-popover")).not.toBeNull());

  const dialog = document.createElement("div");
  dialog.setAttribute("role", "dialog");
  await act(async () => {
    document.body.appendChild(dialog);
  });
  await vi.waitFor(() => expect(document.querySelector(".driver-checklist")).toBeNull());
  expect(document.querySelector(".driver-popover")).toBeNull();

  await act(async () => dialog.remove());
  await vi.waitFor(() => expect(document.querySelector(".driver-checklist-launcher")).toBeVisible());
  expect(panel()).not.toBeVisible();
});

it("供应商引导中点进新建自定义供应商表单时无缝切入两步表单实操引导", async () => {
  vi.spyOn(API, "getOnboardingStatus").mockResolvedValue({ seen: false });
  const router = memoryLocation({ path: "/app/settings?section=providers&cap=image", record: true });
  await act(async () => {
    render(
      <Router hook={router.hook} searchHook={router.searchHook}>
        <OnboardingTour />
        <Route path="/app/settings">
          <div>
            <div data-onboarding="provider-filters">筛选栏</div>
            <button type="button" data-onboarding="provider-add-custom">+ 自定义供应商</button>
            <div data-onboarding="provider-gallery">供应商列表</div>
            <div data-onboarding="custom-provider-connect">连接表单</div>
            <div data-onboarding="custom-provider-models">模型同步</div>
          </div>
        </Route>
      </Router>,
    );
  });

  await vi.waitFor(() => expect(document.querySelector(".driver-checklist-launcher")).toBeVisible());
  await userEvent.click(screen.getByRole("button", { name: /快速上手/ }));
  await userEvent.click(within(panel()!).getByRole("button", { name: /配置图像或视频供应商/ }));
  await vi.waitFor(() =>
    expect(document.querySelector(".driver-popover-title")).toHaveTextContent("按能力筛选"),
  );
  await userEvent.click(within(document.querySelector<HTMLElement>(".driver-popover")!).getByRole("button", { name: "下一步" }));
  await vi.waitFor(() =>
    expect(document.querySelector(".driver-popover-title")).toHaveTextContent("自定义供应商"),
  );

  await act(async () => {
    router.navigate("/app/settings?section=providers&custom=new");
  });
  await vi.waitFor(() =>
    expect(document.querySelector(".driver-popover-title")).toHaveTextContent("填写连接信息"),
  );
  await userEvent.click(within(document.querySelector<HTMLElement>(".driver-popover")!).getByRole("button", { name: "下一步" }));
  await vi.waitFor(() =>
    expect(document.querySelector(".driver-popover-title")).toHaveTextContent("同步模型并保存"),
  );
});

it("Agent 引导优先推荐左侧订阅直连，其次再介绍右侧 API 密钥（Pi 引擎）", async () => {
  vi.spyOn(API, "getOnboardingStatus").mockResolvedValue({ seen: false });
  const router = memoryLocation({ path: "/app/settings?section=arcreel-agent", record: true });
  await act(async () => {
    render(
      <Router hook={router.hook} searchHook={router.searchHook}>
        <OnboardingTour />
        <Route path="/app/settings">
          <div>
            <div data-onboarding="agent-direct">登录订阅账号或本地工具</div>
            <div data-onboarding="agent-start">使用 API 密钥</div>
          </div>
        </Route>
      </Router>,
    );
  });

  await vi.waitFor(() => expect(document.querySelector(".driver-checklist-launcher")).toBeVisible());
  await userEvent.click(screen.getByRole("button", { name: /快速上手/ }));
  await userEvent.click(within(panel()!).getByRole("button", { name: /配置创作 Agent/ }));
  await vi.waitFor(() =>
    expect(document.querySelector(".driver-popover-title")).toHaveTextContent("登录订阅账号或本地工具"),
  );
  await userEvent.click(within(document.querySelector<HTMLElement>(".driver-popover")!).getByRole("button", { name: "下一步" }));
  await vi.waitFor(() =>
    expect(document.querySelector(".driver-popover-title")).toHaveTextContent("使用 API 密钥"),
  );
});
