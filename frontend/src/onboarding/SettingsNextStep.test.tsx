import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { API } from "@/api";
import { useConfigStatusStore } from "@/stores/config-status-store";
import { useOnboardingStore } from "@/stores/onboarding-store";
import { useProjectsStore } from "@/stores/projects-store";
import { SettingsNextStep } from "./SettingsNextStep";

const noProject = { sample_project: null, first_project: null, has_project: false, first_creation: false };

beforeEach(() => {
  sessionStorage.clear();
  useOnboardingStore.setState({ ...useOnboardingStore.getInitialState(), seen: false, progress: noProject }, true);
  useProjectsStore.setState(useProjectsStore.getInitialState(), true);
  useConfigStatusStore.setState({ initialized: true, availableMediaTypes: ["image"], isEmbeddedAgentConfigured: false });
  vi.spyOn(API, "getOnboardingProgress").mockResolvedValue(noProject);
});

afterEach(() => {
  vi.restoreAllMocks();
});

function mount(page: "providers" | "agent") {
  const router = memoryLocation({ path: "/app/settings", record: true });
  render(<Router hook={router.hook} searchHook={router.searchHook}><SettingsNextStep page={page} /></Router>);
  return router;
}

it("引导进行中且供应商就绪时，一键进入创作 Agent 配置；两者都就绪且没有项目时去大厅新建首个项目", async () => {
  const router = mount("providers");
  await userEvent.click(screen.getByRole("button", { name: "下一步：配置创作 Agent" }));
  expect(router.history.at(-1)).toBe("/app/settings?section=arcreel-agent");

  act(() => useConfigStatusStore.setState({ isEmbeddedAgentConfigured: true }));
  await userEvent.click(screen.getByRole("button", { name: "新建首个项目" }));
  expect(router.history.at(-1)).toBe("/app/studio");
  expect(useOnboardingStore.getState().newProjectRequested).toBe(true);
});

it.each(["agent", "providers"] as const)("尚未配置 %s 时不提示创建首个项目", (page) => {
  if (page === "providers") {
    useConfigStatusStore.setState({ availableMediaTypes: [], isEmbeddedAgentConfigured: true });
  }
  mount(page);
  expect(screen.queryByRole("button", { name: "新建首个项目" })).not.toBeInTheDocument();
});

it("从项目进入设置时，配置就绪后提供返回该项目继续创作", async () => {
  sessionStorage.setItem("arcreel:returnTo", "/app/studio/demo/episodes/1/script");
  useProjectsStore.setState({ projects: [{ name: "demo", title: "雨夜", style: "", thumbnail: null, status: {}, last_activity_at: null }] });
  const router = mount("providers");
  await userEvent.click(screen.getByRole("button", { name: "返回《雨夜》" }));
  expect(router.history.at(-1)).toBe("/app/studio/demo/episodes/1/script");
});

it("已关闭引导时只在本次配置刚刚就绪后出现", () => {
  useOnboardingStore.setState({ seen: true });
  useConfigStatusStore.setState({ availableMediaTypes: [] });
  mount("providers");
  expect(screen.queryByRole("region", { name: "下一步" })).not.toBeInTheDocument();

  act(() => useConfigStatusStore.setState({ availableMediaTypes: ["video"] }));
  expect(screen.getByRole("region", { name: "下一步" })).toHaveTextContent("图像或视频供应商已就绪。");
});
