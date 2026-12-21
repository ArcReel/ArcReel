import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import userEvent from "@testing-library/user-event";
import { useProjectsStore } from "@/stores/projects-store";
import { makeNarrationSegment } from "@/test/factories";
import { API } from "@/api";
import { useAssistantStore, type DraftRef } from "@/stores/assistant-store";
import { AgentComposer } from "./AgentComposer";

function composer(draftKey = "demo:draft", currentRef: DraftRef | null = null, send = vi.fn().mockResolvedValue(true)) {
  return (
    <AgentComposer
      currentRef={currentRef}
      draftKey={draftKey}
      disabled={false}
      running={false}
      sending={false}
      placeholder=""
      onSend={send}
      onInterrupt={() => {}}
      onQueueAction={async () => true}
      onSwitchConfig={async () => true}
    />
  );
}

function renderComposer(key?: string) {
  return render(composer(key));
}

describe("AgentComposer 草稿", () => {
  beforeEach(() => {
    useAssistantStore.setState(useAssistantStore.getInitialState(), true);
    vi.spyOn(API, "getAgentModelOptions").mockResolvedValue({ agents: [], provider_groups: [], favorites: [] });
  });

  it("切换画布不会附上引用，发送时保留原文", async () => {
    const send = vi.fn().mockResolvedValue(true);
    const view = render(composer("demo:s", { kind: "episode", episode_id: 1 }, send));
    const input = screen.getByRole("combobox", { name: "Agent 输入" });
    fireEvent.change(input, { target: { value: "改成雨夜" } });
    view.rerender(composer("demo:s", { kind: "shot", episode_id: 2, shot_id: "B02" }, send));
    expect(screen.queryByTestId("studio-agent-draft-ref")).not.toBeInTheDocument();
    await act(async () => { fireEvent.keyDown(input, { key: "Enter" }); });
    expect(send).toHaveBeenCalledWith("改成雨夜", undefined);
  });

  it("键盘与加号共用引用列表，当前项置顶，选择去重并独立移除", async () => {
    const user = userEvent.setup();
    useProjectsStore.setState({
      currentProjectName: "demo",
      currentProjectData: {
        title: "Demo", content_mode: "narration", style: "", episodes: [{ episode: 1, title: "雨夜", script_file: "E1.json" }],
        characters: { Alice: { description: "" } }, scenes: { Park: { description: "" } },
        props: { Pen: { description: "" } }, products: { Tea: { description: "" } },
      },
      currentScripts: { "E1.json": { episode: 1, title: "雨夜", content_mode: "narration", novel: { title: "", chapter: "" }, segments: [makeNarrationSegment({ segment_id: "S1", novel_text: "出发" })] } },
    });
    const send = vi.fn().mockResolvedValue(true);
    render(composer("demo:s", { kind: "shot", episode_id: 1, shot_id: "S1" }, send));
    const input = screen.getByRole("combobox", { name: "Agent 输入" });
    await user.type(input, "修改@");
    expect(await screen.findAllByRole("option")).toHaveLength(6);
    expect(screen.getByRole("option", { selected: true })).toHaveTextContent(/S1.*当前视图/);
    await user.keyboard("{ArrowDown}");
    expect(screen.getByRole("option", { selected: true })).toHaveTextContent("雨夜");
    await user.keyboard("{ArrowUp}{Enter}");
    expect(input).toHaveValue("修改");
    await user.keyboard("@ali");
    expect(await screen.findAllByRole("option")).toHaveLength(1);
    await user.keyboard("{Enter}");
    expect(screen.getAllByTestId("studio-agent-draft-ref")).toHaveLength(2);
    await user.click(screen.getByRole("button", { name: "添加图片或引用" }));
    await user.click(await screen.findByRole("menuitem", { name: "引用项目内容" }));
    expect(await screen.findAllByRole("option")).toHaveLength(4);
    await user.click(screen.getByRole("option", { name: /Tea/ }));
    await user.click(screen.getByRole("button", { name: /不附上.*Alice/ }));
    expect(screen.getAllByTestId("studio-agent-draft-ref")).toHaveLength(2);
    await user.type(input, "@Pen{Shift>}{Enter}{/Shift}");
    expect(input).toHaveValue("修改 @Pen\n");
    expect(screen.getAllByTestId("studio-agent-draft-ref")).toHaveLength(2);
    await user.clear(input);
    await user.type(input, "@unknown{Enter}");
    expect(send).toHaveBeenCalledWith("@unknown", undefined);
    send.mockClear();
    await user.clear(input);
    await user.type(input, "@Pen{Escape}");
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
    expect(send).not.toHaveBeenCalled();
    await user.clear(input);
    await user.type(input, "修改雨夜");
    (input as HTMLTextAreaElement).setSelectionRange(2, 2);
    await user.click(screen.getByRole("button", { name: "添加图片或引用" }));
    await user.click(await screen.findByRole("menuitem", { name: "引用项目内容" }));
    await user.click(await screen.findByRole("option", { name: /Park/ }));
    expect(input).toHaveValue("修改 雨夜");
    await user.clear(input);
    await user.type(input, "改成雨夜{Enter}");
    expect(send).toHaveBeenCalledWith("改成雨夜", undefined);
  });

  it("输入框为空时填入预填文本；已有草稿时只追加，不覆盖", async () => {
    renderComposer();
    const input = screen.getByRole("combobox", { name: "Agent 输入" });

    act(() => useAssistantStore.getState().setInput("为第 1 集生成脚本"));
    expect(input).toHaveValue("为第 1 集生成脚本");

    fireEvent.change(input, { target: { value: "我自己的草稿" } });
    await act(async () => {
      useAssistantStore.getState().setInput("请检查第 1 集脚本");
    });
    expect(input).toHaveValue("我自己的草稿\n请检查第 1 集脚本");

    // 重复预填同一段不会叠加
    await act(async () => {
      useAssistantStore.getState().setInput("请检查第 1 集脚本");
    });
    expect(input).toHaveValue("我自己的草稿\n请检查第 1 集脚本");
  });

  it("面板关闭时写入的预填在打开后接上；关闭再打开时草稿按会话还原", async () => {
    useAssistantStore.getState().setInput("请拆分第 1 集镜头");
    const first = renderComposer("demo:draft");
    const input = () => screen.getByRole("combobox", { name: "Agent 输入" });
    expect(input()).toHaveValue("请拆分第 1 集镜头");
    await act(async () => {});
    expect(useAssistantStore.getState().input).toBe("");

    fireEvent.change(input(), { target: { value: "先看第 3 镜" } });
    first.unmount();
    renderComposer("demo:s-2").unmount();
    renderComposer("demo:draft");
    expect(input()).toHaveValue("先看第 3 镜");
  });
});
