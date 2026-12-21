import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { episodesApi } from "@/api/episodes";
import { useProjectsStore } from "@/stores/projects-store";
import { StudioContext, type StudioContextValue } from "./studio-context";
import ProjectSourceWorkspace from "./StudioProjectSource";

afterEach(() => {
  vi.restoreAllMocks();
  useProjectsStore.setState(useProjectsStore.getInitialState(), true);
});

it("分集结束后仍可查找原文和追加导入，不能再次切分", async () => {
  vi.spyOn(episodesApi, "getWholeSource").mockResolvedValue({ exhausted: true, text: "春风\n\n秋风" });
  useProjectsStore.setState({ currentProjectName: "demo", currentProjectData: {
    title: "故事", content_mode: "drama", style: "", characters: {}, episodes: [],
    whole_source_files: [{ source_file: "source/book.txt", source_kind: "novel" }],
  } });
  const context = { location: { project: "demo", view: "source" } } as StudioContextValue;
  render(<StudioContext.Provider value={context}>
    <ProjectSourceWorkspace>{stage => stage}</ProjectSourceWorkspace>
  </StudioContext.Provider>);
  expect(await screen.findByText("原文已全部分集")).toBeVisible();
  expect(screen.getByText("春风")).toBeVisible();
  expect(screen.queryByRole("button", { name: /切到此处|AI 自动分集/ })).not.toBeInTheDocument();
  const search = screen.getByRole("searchbox", { name: "查找原文" });
  fireEvent.change(search, { target: { value: "风" } });
  expect(screen.getByText("1 / 2")).toBeVisible();
  fireEvent.keyDown(search, { key: "Enter" });
  expect(screen.getByText("2 / 2")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "导入" }));
  expect(screen.getByRole("textbox", { name: "导入" })).toBeVisible();
});

function renderStory(imported = true) {
  vi.spyOn(episodesApi, "getWholeSource").mockResolvedValue(null);
  useProjectsStore.setState({ currentProjectName: "demo", currentProjectData: {
    title: "故事", content_mode: "drama", style: "", characters: {}, episodes: [],
    whole_source_files: imported ? [{ source_file: "source/book.txt", source_kind: "novel" }] : [],
  } });
  const context = { location: { project: "demo", view: "source" } } as StudioContextValue;
  render(<StudioContext.Provider value={context}>
    <ProjectSourceWorkspace>{(stage, inspector) => <>{stage}{inspector}</>}</ProjectSourceWorkspace>
  </StudioContext.Provider>);
}

it("导入后可按需生成故事设定，失败时仍能手动填写", async () => {
  const generate = vi.spyOn(episodesApi, "generateOverview").mockResolvedValue({ overview: null, overview_error: "请先配置文本模型" });
  renderStory();
  const ai = screen.getByRole("button", { name: "AI 生成故事设定" });
  expect(ai).toHaveClass("bg-primary");
  fireEvent.click(ai);
  expect(ai).toBeDisabled();
  expect(generate).toHaveBeenCalledWith("demo");
  expect(await screen.findByText("请先配置文本模型")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "手动填写" }));
  expect(screen.getByRole("button", { name: "保存" })).toBeVisible();
  expect(screen.queryByText("请先配置文本模型")).not.toBeInTheDocument();
});

it("生成成功后刷新项目", async () => {
  vi.spyOn(episodesApi, "generateOverview").mockResolvedValue({ overview: { synopsis: "新故事" }, updated_at: "now" });
  const refresh = vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");
  renderStory();
  fireEvent.click(screen.getByRole("button", { name: "AI 生成故事设定" }));
  await waitFor(() => expect(refresh).toHaveBeenCalledWith("demo", undefined));
});

it("首次导入前只提示自动分析并提供手动入口", async () => {
  renderStory(false);
  expect(await screen.findByRole("button", { name: "手动填写" })).toBeVisible();
  expect(screen.queryByRole("button", { name: "AI 生成故事设定" })).not.toBeInTheDocument();
});
