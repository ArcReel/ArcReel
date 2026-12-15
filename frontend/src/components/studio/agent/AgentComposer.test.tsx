import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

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
    vi.spyOn(API, "getAgentModelOptions").mockResolvedValue({ direct_connections: [], provider_groups: [], favorites: [] });
  });

  it("切镜时保留原镜号，改绑后只发送新镜号与集号", async () => {
    const send = vi.fn().mockResolvedValue(true);
    const shot = (id: string, episode: number) => composer("demo:s", { kind: "shot", episode_id: episode, shot_id: id }, send);
    const view = render(shot("A01", 1));
    const input = screen.getByRole("combobox", { name: "Agent 输入" });
    fireEvent.change(input, { target: { value: "改成雨夜" } });
    view.rerender(shot("B02", 2));
    expect(screen.getByText(/仍发给.*A01/)).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: /改为当前.*B02/ }));
    await act(async () => { fireEvent.keyDown(input, { key: "Enter" }); });
    expect(send).toHaveBeenCalledWith("改成雨夜\n\n（针对第 2 集 · 镜头 B02）", undefined, 2);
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
