import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { API } from "@/api";
import i18n from "@/i18n";
import { useAssistantStore } from "@/stores/assistant-store";
import type { SkillInfo } from "@/types";
import { AgentComposer } from "./AgentComposer";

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
  skill("generate-script", "LLM script trigger", "file-text"),
  skill("generate-storyboard", "LLM storyboard trigger", "images"),
  skill("manage-project", "LLM project trigger", "sliders-horizontal"),
];

function renderComposer(onSend = vi.fn().mockResolvedValue(true)) {
  return {
    onSend,
    ...render(
      <AgentComposer
        currentRef={null} draftKey="demo:draft"
        disabled={false}
        running={false}
        sending={false}
        placeholder="输入消息"
        onSend={onSend}
        onInterrupt={vi.fn()}
        onQueueAction={async () => true}
        onSwitchConfig={vi.fn().mockResolvedValue(true)}
      />,
    ),
  };
}

describe("SlashCommandMenu & AgentComposer slash interaction", () => {
  beforeEach(() => {
    vi.spyOn(API, "getAgentModelOptions").mockResolvedValue({ agents: [], provider_groups: [] });
    useAssistantStore.setState({ skills: SKILLS });
  });

  afterEach(async () => {
    await act(async () => {
      await i18n.changeLanguage("zh");
    });
  });

  it("shows custom scope and description and hides skills that cannot be invoked", async () => {
    useAssistantStore.getState().setSkills([
      { ...skill("edit-video", "Custom editor", "zap"), scope: "global" },
      { ...skill("mix", "Audio", "zap"), scope: "unmanaged" },
      { ...skill("hidden", "Hidden", "zap"), user_invocable: false },
    ]);
    renderComposer();
    fireEvent.change(screen.getByPlaceholderText("输入消息"), { target: { value: "/", selectionStart: 1 } });
    expect(await screen.findByText("Custom editor")).toBeInTheDocument();
    expect(screen.getByText("全局")).toBeInTheDocument();
    expect(screen.getByText("未托管")).toBeInTheDocument();
    expect(screen.queryByText("/hidden")).not.toBeInTheDocument();
  });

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
});
