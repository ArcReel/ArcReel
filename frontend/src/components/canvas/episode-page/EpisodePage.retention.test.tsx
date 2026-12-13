import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { API } from "@/api";
import { LeaveGuardProvider } from "@/components/shared/edit-unit/LeaveGuard";
import { useProjectsStore } from "@/stores/projects-store";
import type { EpisodeScript, ProjectData } from "@/types";
import { makeNarrationSegment } from "@/test/factories";
import { TimelineCanvas } from "@/components/canvas/timeline/TimelineCanvas";
import { EpisodePage } from "./EpisodePage";

vi.mock("@/components/workflow/WorkflowPanel", () => ({ WorkflowPanel: () => null }));

describe("EpisodePage 外部替换编辑器", () => {
  it.each(["script", "episode"])("外部移除 %s 时保留可见分镜，放弃后才离开", async (removed) => {
    vi.spyOn(API, "getSourceContent").mockResolvedValue("集原文");
    const project: ProjectData = { title: "测试", style: "", content_mode: "narration", characters: {}, episodes: [{ episode: 1, title: "第一集", script_file: "episode_1.json", source_origin: "own" }] };
    const script: EpisodeScript = { episode: 1, title: "第一集", novel: { title: "小说", chapter: "第一章" }, content_mode: "narration", segments: [makeNarrationSegment({ image_prompt: "正式分镜画面" })] };
    useProjectsStore.setState({ currentProjectName: "demo", currentProjectData: project });
    const page = (data: ProjectData, value: EpisodeScript | null) => <LeaveGuardProvider><EpisodePage projectName="demo" episode={1} projectData={data} script={value} demo={false} onSaveTitle={vi.fn()} onViewUnit={vi.fn()} renderCanvas={(context) => <TimelineCanvas {...context} projectName="demo" episode={1} projectData={data} episodeScript={value} scriptFile="episode_1.json" onUpdatePrompt={vi.fn().mockResolvedValue(true)} />} /></LeaveGuardProvider>;
    const { rerender } = render(page(project, script));
    fireEvent.change(screen.getByDisplayValue("正式分镜画面"), { target: { value: "不能丢失的分镜修改" } });
    rerender(page(removed === "episode" ? { ...project, episodes: [] } : project, null));
    expect(screen.getByDisplayValue("不能丢失的分镜修改")).toBeInTheDocument();
    expect(screen.getByText(/本集(脚本已被移除|已被删除)/)).toHaveAttribute("role", "status");
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "放弃修改" }));
    expect(screen.queryByDisplayValue("不能丢失的分镜修改")).not.toBeInTheDocument();
  });

});
