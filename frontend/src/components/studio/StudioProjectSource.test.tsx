import { fireEvent, render, screen } from "@testing-library/react";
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
