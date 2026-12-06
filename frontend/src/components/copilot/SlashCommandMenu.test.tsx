import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import i18n from "@/i18n";
import { useAssistantStore } from "@/stores/assistant-store";
import type { SkillInfo } from "@/types";
import { AgentComposer } from "./AgentComposer";
import { sortSlashSkills } from "./SlashCommandMenu";

const skill = (name: string, description: string, icon: string): SkillInfo => ({
  name,
  description,
  icon,
  scope: "project",
  path: `.claude/skills/${name}/SKILL.md`,
});

const SKILLS: SkillInfo[] = [
  skill("adapt-custom-endpoint", "当用户要求接入自定义端点时使用", "zap"),
  skill("edit-video", "LLM edit trigger", "scissors"),
  skill("generate-assets", "LLM assets trigger", "users"),
  skill("generate-grid", "LLM grid trigger", "grid-2x2"),
  skill("generate-narration-audio", "LLM audio trigger", "audio-lines"),
  skill("generate-storyboard", "LLM storyboard trigger", "images"),
  skill("generate-video", "LLM video trigger", "film"),
  skill("video-workflow", "LLM workflow trigger", "clapperboard"),
];

function renderComposer(onSend = vi.fn().mockResolvedValue(true)) {
  return {
    onSend,
    ...render(
      <AgentComposer
        disabled={false}
        running={false}
        sending={false}
        placeholder="输入消息"
        onSend={onSend}
        onInterrupt={vi.fn()}
        onWithdrawQueued={vi.fn().mockResolvedValue(undefined)}
        onResendQueued={vi.fn().mockResolvedValue(undefined)}
        onSendQueuedNow={vi.fn().mockResolvedValue(undefined)}
        onSwitchConfig={vi.fn().mockResolvedValue(true)}
      />,
    ),
  };
}

describe("SlashCommandMenu & AgentComposer slash interaction", () => {
  beforeEach(() => {
    useAssistantStore.setState({ skills: SKILLS });
  });

  afterEach(async () => {
    await act(async () => {
      await i18n.changeLanguage("zh");
    });
  });

  it("orders skills by creator task frequency and pins adapt-custom-endpoint last", () => {
    expect(sortSlashSkills(SKILLS).map((s) => s.name)).toEqual([
      "video-workflow",
      "generate-assets",
      "generate-storyboard",
      "generate-grid",
      "generate-video",
      "generate-narration-audio",
      "edit-video",
      "adapt-custom-endpoint",
    ]);
  });

  it("shows localized user-facing one-line descriptions, searches by them, and keeps keyboard default aligned with visual first item", async () => {
    renderComposer();
    const input = screen.getByPlaceholderText("输入消息") as HTMLTextAreaElement;

    fireEvent.change(input, { target: { value: "/", selectionStart: 1 } });

    const options = await screen.findAllByRole("option");
    expect(options[0]).toHaveTextContent("视频创作工作流");
    expect(options[0]).toHaveTextContent("/video-workflow");
    expect(options[0]).toHaveTextContent("串联新建项目、分集规划、脚本、资产与成片的完整流程");
    expect(options[0]).not.toHaveTextContent("LLM workflow trigger");
    expect(options.at(-1)).toHaveTextContent("/adapt-custom-endpoint");
    expect(options[0]).toHaveAttribute("aria-selected", "true");

    fireEvent.keyDown(input, { key: "ArrowDown" });
    await waitFor(() => expect(options[1]).toHaveAttribute("aria-selected", "true"));
    fireEvent.keyDown(input, { key: "Escape" });

    fireEvent.change(input, { target: { value: "", selectionStart: 0 } });
    fireEvent.change(input, { target: { value: "/", selectionStart: 1 } });
    const reopened = await screen.findAllByRole("option");
    expect(reopened[0]).toHaveAttribute("aria-selected", "true");

    fireEvent.change(input, { target: { value: "/剪映草稿", selectionStart: 5 } });
    const filtered = await screen.findAllByRole("option");
    expect(filtered).toHaveLength(1);
    expect(filtered[0]).toHaveTextContent("/edit-video");
    expect(filtered[0]).toHaveAttribute("aria-selected", "true");

    fireEvent.keyDown(input, { key: "Enter" });
    expect(input.value).toBe("/edit-video ");
  });

  it.each([
    ["en", "Video creation", "/video-workflow"],
    ["en", "Generate asset", "/generate-assets"],
    ["ru", "Процесс видео", "/video-workflow"],
    ["vi", "sáng tạo video", "/video-workflow"],
    ["en", "Jianying", "/edit-video"],
    ["ru", "музыку", "/edit-video"],
    ["vi", "nhạc", "/edit-video"],
  ] as const)("selects the localized %s query %s", async (locale, query, expectedCommand) => {
    await act(async () => {
      await i18n.changeLanguage(locale);
    });
    renderComposer();
    const input = screen.getByPlaceholderText("输入消息");
    fireEvent.change(input, { target: { value: `/${query}`, selectionStart: query.length + 1 } });
    const options = await screen.findAllByRole("option");
    expect(options[0]).toHaveTextContent(expectedCommand);
    expect(options[0]).toHaveAttribute("aria-selected", "true");
    fireEvent.keyDown(input, { key: "Enter" });
    expect(input).toHaveValue(expectedCommand + " ");
  });

  it.each(["/edit-video ", "/edit-video make it faster", "/ Video", "/Video\ncreation"])(
    "keeps the slash menu closed for %j",
    async (value) => {
      renderComposer();
      const input = screen.getByPlaceholderText("输入消息");
      fireEvent.change(input, { target: { value: "/", selectionStart: 1 } });
      await screen.findAllByRole("option");
      fireEvent.change(input, { target: { value, selectionStart: value.length } });
      await waitFor(() => expect(screen.queryByRole("option")).not.toBeInTheDocument());
    },
  );

  it("keeps a committed slash command closed and submits on Enter after skills load asynchronously", async () => {
    useAssistantStore.setState({ skills: [] });
    const { onSend } = renderComposer();
    const input = screen.getByPlaceholderText("输入消息");

    fireEvent.change(input, { target: { value: "/edit-video ", selectionStart: 12 } });
    expect(screen.queryByRole("option")).not.toBeInTheDocument();

    act(() => {
      useAssistantStore.setState({ skills: SKILLS });
    });

    expect(screen.queryByRole("option")).not.toBeInTheDocument();
    fireEvent.keyDown(input, { key: "Enter" });
    expect(onSend).toHaveBeenCalledWith("/edit-video", undefined);
  });

  it("opens multi-word slash search once skills finish loading asynchronously", async () => {
    await act(async () => {
      await i18n.changeLanguage("en");
    });
    useAssistantStore.setState({ skills: [] });
    renderComposer();
    const input = screen.getByPlaceholderText("输入消息");

    fireEvent.change(input, { target: { value: "/Video creation", selectionStart: 15 } });
    expect(screen.queryByRole("option")).not.toBeInTheDocument();

    act(() => {
      useAssistantStore.setState({ skills: SKILLS });
    });

    const options = await screen.findAllByRole("option");
    expect(options[0]).toHaveTextContent("/video-workflow");
  });
});
