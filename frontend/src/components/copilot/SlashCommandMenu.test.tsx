import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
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
