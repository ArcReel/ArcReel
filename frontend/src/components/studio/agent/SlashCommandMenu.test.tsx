import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { API } from "@/api";
import i18n from "@/i18n";
import { useAssistantStore } from "@/stores/assistant-store";
import type { SkillInfo } from "@/types";
import { StudioContext, type StudioContextValue } from "../studio-context";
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
];

const COMPACT_SKILLS: SkillInfo[] = [
  { ...skill("compact", "", ""), scope: "engine", kind: "command" },
  { ...skill("compact", "", ""), title: "精简脚本", trigger: "/skill:compact" },
];

function renderComposer(onSend = vi.fn().mockResolvedValue(true)) {
  const go = vi.fn();
  const studio = { go, location: { project: "demo" } } as unknown as StudioContextValue;
  return {
    onSend, go,
    ...render(
      <StudioContext.Provider value={studio}>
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
        />
      </StudioContext.Provider>,
    ),
  };
}

describe("SlashCommandMenu & AgentComposer slash interaction", () => {
  beforeEach(() => {
    vi.spyOn(API, "getAgentModelOptions").mockResolvedValue({ agents: [], provider_groups: [] });
    useAssistantStore.setState({ ...useAssistantStore.getInitialState(), skills: SKILLS });
  });

  afterEach(async () => {
    await act(async () => {
      await i18n.changeLanguage("zh");
    });
  });

  it("lists session commands first and keeps skills available inside a prompt", async () => {
    useAssistantStore.setState({ skills: [
      ...SKILLS,
      { ...skill("review", "Review changes", ""), scope: "engine", kind: "command" },
      { ...skill("compact", "", ""), scope: "engine", kind: "command", argument_hint: "[instructions]" },
    ] });
    renderComposer();
    const input = screen.getByPlaceholderText("输入消息");
    fireEvent.change(input, { target: { value: "/" } });
    expect(await screen.findByText("会话指令")).toBeInTheDocument();
    expect(screen.getAllByRole("option")[0]).toHaveTextContent("/review");
    expect(screen.queryByText("/compact")).not.toBeInTheDocument();
    act(() => useAssistantStore.setState({ currentSessionId: "session" }));
    fireEvent.change(input, { target: { value: "  /" } });
    expect(await screen.findByText("压缩上下文")).toBeInTheDocument();
    expect(screen.getAllByRole("option")[0]).toHaveTextContent("/compact");
    expect(screen.getByText("[可选指示]")).toBeInTheDocument();
    expect(screen.getByText("总结当前对话历史，释放上下文窗口")).toBeInTheDocument();
    fireEvent.change(input, { target: { value: "please /" } });
    expect(screen.queryByText("会话指令")).not.toBeInTheDocument();
    expect(screen.getByText("/edit-video")).toBeInTheDocument();
  });

  it("keeps compact skills distinct from native compaction in drafts and sessions", async () => {
    useAssistantStore.getState().setSkills(COMPACT_SKILLS);
    const { onSend } = renderComposer();
    const input = screen.getByPlaceholderText("输入消息");
    fireEvent.change(input, { target: { value: "/skill:comp" } });
    fireEvent.click(await screen.findByText("精简脚本"));
    expect(input).toHaveValue("/skill:compact ");
    act(() => useAssistantStore.setState({ currentSessionId: "session" }));
    fireEvent.change(input, { target: { value: "/" } });
    expect(await screen.findByText("/compact")).toBeInTheDocument();
    expect(screen.getByText("/skill:compact")).toBeInTheDocument();
    expect(screen.queryByText("本机")).not.toBeInTheDocument();
    fireEvent.keyDown(input, { key: "ArrowDown" });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(input).toHaveValue("/skill:compact ");
    fireEvent.change(input, { target: { value: "/skill:compact script" } });
    expect(screen.queryByRole("option")).not.toBeInTheDocument();
    fireEvent.keyDown(input, { key: "Enter" });
    expect(onSend).toHaveBeenCalledExactlyOnceWith("/skill:compact script", undefined);
  });

  it.each(["/comp", "/compact"])("prefers the session command for %s and labels only the skill", async value => {
    useAssistantStore.setState({ currentSessionId: "session", skills: COMPACT_SKILLS });
    renderComposer();
    const input = screen.getByPlaceholderText("输入消息");
    fireEvent.change(input, { target: { value } });
    const [command, project] = await screen.findAllByRole("option");
    expect(command).toHaveTextContent("/compact");
    expect(project).toHaveTextContent("/skill:compact");
    expect(project).toHaveTextContent("项目");
    expect(screen.queryByText("本机")).not.toBeInTheDocument();
    fireEvent.keyDown(input, { key: "Enter" });
    expect(input).toHaveValue("/compact ");
  });

  it("completes the qualified skill trigger in an active session", async () => {
    useAssistantStore.setState({ currentSessionId: "session", skills: COMPACT_SKILLS });
    renderComposer();
    const input = screen.getByPlaceholderText("输入消息");
    fireEvent.change(input, { target: { value: "/skill:comp" } });
    expect((await screen.findAllByRole("option"))[0]).toHaveTextContent("/skill:compact");
    expect(screen.queryByText("/compact")).not.toBeInTheDocument();
    fireEvent.keyDown(input, { key: "Enter" });
    expect(input).toHaveValue("/skill:compact ");
  });

  it("matches only machine skills by engine scope in an active session", async () => {
    useAssistantStore.setState({ currentSessionId: "session", skills: [
      ...COMPACT_SKILLS,
      { ...skill("local", "", ""), scope: "engine" },
    ] });
    renderComposer();
    fireEvent.change(screen.getByPlaceholderText("输入消息"), { target: { value: "/engine" } });
    expect(await screen.findByText("/local")).toBeInTheDocument();
    expect(screen.queryByText("/compact")).not.toBeInTheDocument();
  });

  it("shows the selected skill icon but keeps the command icon for session commands", async () => {
    useAssistantStore.getState().setSkills([
      skill("shoot", "Plan a shoot", "clapperboard"),
      { ...skill("review", "Review changes", "clapperboard"), scope: "engine", kind: "command" },
    ]);
    renderComposer();
    fireEvent.change(screen.getByPlaceholderText("输入消息"), { target: { value: "/" } });
    const command = await screen.findByRole("option", { name: /\/review/ });
    expect(command.querySelector("svg")).toHaveClass("lucide-minimize-2");
    const custom = screen.getByRole("option", { name: /\/shoot/ });
    expect(custom.querySelector("svg")).toHaveClass("lucide-clapperboard");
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
    expect(screen.getByText("本机")).toBeInTheDocument();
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

  it("groups workflow, custom and machine skills in keyboard order", async () => {
    useAssistantStore.getState().setSkills([
      { ...skill("local", "Machine", "zap"), scope: "engine" },
      { ...skill("skill-creator", "", "wrench"), scope: "builtin" },
      { ...skill("generate-script", "", "file-text"), scope: "builtin" },
      { ...skill("aaa", "", "wand"), scope: "global" },
      skill("zzz", "", "wand"),
    ]);
    renderComposer();
    const input = screen.getByPlaceholderText("输入消息");
    fireEvent.change(input, { target: { value: "/" } });
    expect(await screen.findByText("内置创作技能")).toBeInTheDocument();
    expect(screen.getByText("项目与全局技能")).toBeInTheDocument();
    expect(screen.getByText("本机技能")).toBeInTheDocument();
    expect(screen.getAllByRole("option").map(row => row.getAttribute("data-value")).slice(0, 5))
      .toEqual(["skill:generate-script", "skill:skill-creator", "skill:zzz", "skill:aaa", "skill:local"]);
    fireEvent.keyDown(input, { key: "ArrowDown" });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(input).toHaveValue("/skill-creator ");
  });

  it("matches every word across the command name and localized title", async () => {
    await i18n.changeLanguage("en");
    useAssistantStore.getState().setSkills([
      { ...skill("edit-video", "", "scissors"), scope: "builtin" },
      skill("video-only", "preview", ""),
      skill("export-only", "deliver", ""),
    ]);
    renderComposer();
    fireEvent.change(screen.getByPlaceholderText("输入消息"), { target: { value: "/video  export" } });
    expect((await screen.findAllByRole("option")).map(row => row.getAttribute("data-value"))).toEqual(["skill:edit-video", "@manage"]);
  });

  it("ranks exact, prefix, title, boundary, short and full description matches", async () => {
    useAssistantStore.getState().setSkills([
      skill("long", "mix", ""),
      { ...skill("short", "", ""), short_description: "mix" },
      skill("audio-mix", "", ""),
      { ...skill("label", "", ""), metadata: { title: "Mix sound" } },
      skill("mixer", "", ""),
      skill("mix", "", ""),
    ]);
    renderComposer();
    fireEvent.change(screen.getByPlaceholderText("输入消息"), { target: { value: "/mix" } });
    expect((await screen.findAllByRole("option")).slice(0, 6).map(row => row.getAttribute("data-value")))
      .toEqual(["skill:mix", "skill:mixer", "skill:label", "skill:audio-mix", "skill:short", "skill:long"]);
    expect(screen.getAllByText("项目")).toHaveLength(6);
  });

  it.each(["16/9", "/2026"])("submits %s with Enter when no command matches", async value => {
    const { go, onSend } = renderComposer();
    const input = screen.getByPlaceholderText("输入消息");
    fireEvent.change(input, { target: { value } });
    await act(async () => { fireEvent.keyDown(input, { key: "Enter" }); });
    expect(onSend).toHaveBeenCalledWith(value, undefined);
    expect(go).not.toHaveBeenCalled();
  });

  it.each(["click", "keyboard"])("opens skill settings by %s", async method => {
    useAssistantStore.getState().setSkills([skill("mix", "", "")]);
    const { go, onSend } = renderComposer();
    const input = screen.getByPlaceholderText("输入消息");
    fireEvent.change(input, { target: { value: "/" } });
    const manage = await screen.findByText("添加或管理技能…");
    if (method === "click") fireEvent.click(manage);
    else {
      fireEvent.keyDown(input, { key: "ArrowDown" });
      fireEvent.keyDown(input, { key: "Enter" });
    }
    expect(go).toHaveBeenCalledWith({ project: "demo", view: "settings", settingsTab: "skills" });
    expect(onSend).not.toHaveBeenCalled();
  });
});
