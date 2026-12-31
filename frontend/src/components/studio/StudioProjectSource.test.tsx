import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { LeaveGuardProvider } from "@/components/shared/edit-unit/LeaveGuard";
import { useAssistantStore } from "@/stores/assistant-store";
import { episodesApi } from "@/api/episodes";
import { useProjectsStore } from "@/stores/projects-store";
import type { AssistantSessionApi } from "@/hooks/useAssistantSession";
import { StudioAgentContext, StudioContext, type StudioContextValue } from "./studio-context";
import ProjectSourceWorkspace from "./StudioProjectSource";

const agent = { sendMessage: vi.fn().mockResolvedValue(true), createNewSession: vi.fn() } as unknown as AssistantSessionApi;

afterEach(() => {
  useAssistantStore.setState(useAssistantStore.getInitialState(), true);
  vi.clearAllMocks();
  vi.restoreAllMocks();
  useProjectsStore.setState(useProjectsStore.getInitialState(), true);
});

it("分集结束后仍可查找原文和追加导入，不能再次切分", async () => {
  vi.spyOn(episodesApi, "getWholeSource").mockResolvedValue({ exhausted: true, text: "春风\n\n秋风" });
  useProjectsStore.setState({ currentProjectName: "demo", currentProjectData: {
    title: "故事", content_mode: "drama", style: "", characters: {}, episodes: [],
    whole_source_files: [{ source_file: "source/book.txt", source_kind: "novel" }],
  } });
  const context = { openSession: vi.fn(), location: { project: "demo", view: "source" } } as unknown as StudioContextValue;
  render(<StudioContext.Provider value={context}><StudioAgentContext.Provider value={agent}>
    <ProjectSourceWorkspace>{stage => stage}</ProjectSourceWorkspace>
  </StudioAgentContext.Provider></StudioContext.Provider>);
  expect(await screen.findByText("原文已全部分集")).toBeVisible();
  expect(screen.getByText("春风")).toBeVisible();
  expect(screen.queryByRole("button", { name: /手动在此切出一集|辅助切分/ })).not.toBeInTheDocument();
  const search = screen.getByRole("searchbox", { name: "查找原文" });
  fireEvent.change(search, { target: { value: "风" } });
  expect(screen.getByText("1 / 2")).toBeVisible();
  fireEvent.keyDown(search, { key: "Enter" });
  expect(screen.getByText("2 / 2")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "导入" }));
  expect(screen.getByRole("textbox", { name: "导入" })).toBeVisible();
});

function renderStory(imported = true) {
  vi.spyOn(episodesApi, "getWholeSource").mockResolvedValue(imported ? { exhausted: false, text: "秋风", revision: "r1", source_file: "source/book.txt", offset: 0, source_kind: "novel" } : null);
  useProjectsStore.setState({ currentProjectName: "demo", currentProjectData: {
    title: "故事", content_mode: "drama", style: "", characters: {}, episodes: [],
    whole_source_files: imported ? [{ source_file: "source/book.txt", source_kind: "novel" }] : [],
  } });
  const context = { openSession: vi.fn(), location: { project: "demo", view: "source" } } as unknown as StudioContextValue;
  render(<StudioContext.Provider value={context}><StudioAgentContext.Provider value={agent}>
    <LeaveGuardProvider>
      <ProjectSourceWorkspace>{(stage, inspector) => <>{stage}{inspector}</>}</ProjectSourceWorkspace>
    </LeaveGuardProvider>
  </StudioAgentContext.Provider></StudioContext.Provider>);
  return context;
}

it("只在有可导入的原文时阻止离开", async () => {
  renderStory();
  fireEvent.click(await screen.findByRole("button", { name: "导入" }));
  const draft = screen.getByRole("textbox", { name: "导入" });
  const canLeave = () => window.dispatchEvent(new Event("beforeunload", { cancelable: true }));
  fireEvent.change(draft, { target: { value: "秋风" } });
  expect(canLeave()).toBe(false);
  fireEvent.change(draft, { target: { value: "  \n " } });
  expect(canLeave()).toBe(true);
});

it("生成故事设定时不打开会话，仍可手动填写", () => {
  const generate = vi.spyOn(episodesApi, "generateOverview").mockResolvedValue({ overview: { synopsis: "秋风" } });
  vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");
  renderStory();
  fireEvent.click(screen.getByRole("button", { name: "生成故事设定" }));
  expect(generate).toHaveBeenCalledWith("demo");
  expect(agent.sendMessage).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "手动填写" }));
  expect(screen.getByRole("button", { name: "保存" })).toBeVisible();
});

it("辅助切分只预填新会话，手动切分仍由用户选点", async () => {
  const context = renderStory();
  useAssistantStore.setState({ currentSessionId: "other", sending: true, sessionStatus: "running" });
  fireEvent.click(await screen.findByRole("button", { name: "辅助切分" }));
  expect(agent.createNewSession).toHaveBeenCalledOnce();
  expect(context.openSession).toHaveBeenCalledWith("new");
  expect(useAssistantStore.getState().composerDrafts["demo:draft"]).toMatchObject({
    text: "请从当前切分位置继续，按剧情将剩余整本原文切成独立分集，保留已有各集。",
    authoring: { title: "切分剩余原文", episodeId: undefined },
  });
  expect(agent.sendMessage).not.toHaveBeenCalled();
  expect(screen.getByRole("button", { name: "手动在此切出一集" })).toBeDisabled();
});

it("导入前可手动填写故事设定", async () => {
  renderStory(false);
  expect(await screen.findByRole("button", { name: "手动填写" })).toBeVisible();
  expect(screen.queryByRole("button", { name: "生成故事设定" })).not.toBeInTheDocument();
});
