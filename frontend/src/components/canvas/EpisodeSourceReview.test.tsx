import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { API } from "@/api";
import { useAppStore } from "@/stores/app-store";
import { useAssistantStore } from "@/stores/assistant-store";
import { useEpisodeSurfaceStore } from "@/stores/episode-surface-store";
import { useProjectsStore } from "@/stores/projects-store";
import { EpisodeSourceReview } from "./EpisodeSourceReview";
import type { EpisodeMeta } from "@/types";
import type { EpisodeSourceWriteResult } from "@/types/projects/episodes-view";

function written(overrides: Partial<EpisodeSourceWriteResult> = {}): EpisodeSourceWriteResult {
  return {
    success: true,
    episode: 4,
    source_origin: "own",
    applied: true,
    needs_confirmation: false,
    affected_episodes: [],
    ...overrides,
  };
}

function makeEpisode(overrides: Partial<EpisodeMeta> = {}): EpisodeMeta {
  return {
    episode: 1,
    title: "第一章：初遇",
    script_file: "",
    source_origin: "whole_source",
    source_range: { source_file: "source/episode_1.txt", start: 100, end: 340 },
    outline: { story_beats: ["主角登场", "遭遇冲突"] },
    hook: "反派现身",
    ...overrides,
  };
}

const OWN = makeEpisode({ episode: 6, title: "番外", source_origin: "own", source_range: undefined, source_kind: "novel" });

function useDramaProject() {
  useProjectsStore.setState({
    currentProjectData: { title: "Demo", content_mode: "drama", style: "", episodes: [], characters: {} },
  });
}

const sourceBox = () => screen.findByRole("textbox", { name: "本集原文" });

describe("EpisodeSourceReview", () => {
  beforeEach(() => {
    useAppStore.setState(useAppStore.getInitialState(), true);
    useProjectsStore.setState(useProjectsStore.getInitialState(), true);
    useEpisodeSurfaceStore.setState({ request: null });
    useAssistantStore.getState().setInput("");
    vi.restoreAllMocks();
  });

  it("saves the edited source before AI planning, so the plan reads what is on screen", async () => {
    vi.spyOn(API, "getSourceContent").mockResolvedValue("自带的原文");
    vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");
    const order: string[] = [];
    const save = vi.spyOn(API, "updateEpisodeSource").mockImplementation(async () => {
      order.push("save");
      return written({ episode: 6 });
    });
    const plan = vi.spyOn(API, "planScript").mockImplementation(async () => {
      order.push("plan");
      return { batch: { members: [] } } as unknown as Awaited<ReturnType<typeof API.planScript>>;
    });

    render(<EpisodeSourceReview projectName="demo" episode={6} episodes={[OWN]} />);
    fireEvent.change(await sourceBox(), { target: { value: "改过的本集原文" } });
    fireEvent.click(screen.getByRole("button", { name: "AI 规划" }));

    await waitFor(() => expect(plan).toHaveBeenCalledWith("demo", 6, { instructions: null }));
    expect(save).toHaveBeenCalledWith("demo", 6, "改过的本集原文", undefined, false);
    expect(order).toEqual(["save", "plan"]);
  });

  it("hands nothing to the Agent when the edited source fails to save", async () => {
    vi.spyOn(API, "getSourceContent").mockResolvedValue("自带的原文");
    const saveInstructions = vi.spyOn(API, "saveScriptPlanInstructions").mockResolvedValue({ success: true });

    render(<EpisodeSourceReview projectName="demo" episode={6} episodes={[OWN]} />);
    fireEvent.change(await sourceBox(), { target: { value: "  " } });
    fireEvent.click(screen.getByRole("button", { name: "交给 Agent" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("集原文不能为空");
    expect(saveInstructions).not.toHaveBeenCalled();
    expect(useAssistantStore.getState().input).toBe("");
  });

  it("confirms before a kind change stales this episode's script plan, then saves", async () => {
    useDramaProject();
    vi.spyOn(API, "getSourceContent").mockResolvedValue("自带的原文");
    const save = vi
      .spyOn(API, "updateEpisodeSource")
      .mockResolvedValueOnce(written({ episode: 6, applied: false, needs_confirmation: true, affected_episodes: [6] }))
      .mockResolvedValueOnce(written({ episode: 6, affected_episodes: [6] }));
    const refresh = vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");

    render(<EpisodeSourceReview projectName="demo" episode={6} episodes={[OWN]} />);

    await sourceBox();
    await userEvent.click(screen.getByRole("combobox", { name: "源文件类型" }));
    await userEvent.click(await screen.findByRole("option", { name: /^剧本/ }));
    fireEvent.click(screen.getByRole("button", { name: "保存" }));

    const dialog = await screen.findByRole("alertdialog", { name: "修改本集的源文件类型？" });
    expect(within(dialog).getByText("第 1 集：番外")).toBeInTheDocument();
    expect(refresh).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole("button", { name: "保存并修改类型" }));

    await waitFor(() => expect(refresh).toHaveBeenCalledWith("demo", undefined));
    expect(save.mock.calls).toEqual([
      ["demo", 6, "自带的原文", "screenplay", false],
      ["demo", 6, "自带的原文", "screenplay", true],
    ]);
  });

  it("集事件到达后重读原文，保留正在编辑的内容，放弃时采用 Agent 的新内容", async () => {
    vi.spyOn(API, "getSourceContent").mockResolvedValueOnce("原文").mockResolvedValueOnce("Agent 改写的原文");
    render(<EpisodeSourceReview projectName="demo" episode={6} episodes={[OWN]} />);
    fireEvent.change(await sourceBox(), { target: { value: "我的未保存修改" } });
    act(() => useAppStore.getState().invalidateEntities(["episode:6"]));
    expect(await screen.findByText("此内容已被 Agent 更新")).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "本集原文" })).toHaveValue("我的未保存修改");
    fireEvent.click(screen.getByRole("button", { name: "放弃修改" }));
    expect(screen.getByRole("textbox", { name: "本集原文" })).toHaveValue("Agent 改写的原文");
  });
});
