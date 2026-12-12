import { act, fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { API } from "@/api";
import { useAssistantStore } from "@/stores/assistant-store";
import { AgentComposer } from "./AgentComposer";

const noop = async () => {};

function renderComposer(draftKey?: string) {
  return render(
    <AgentComposer
      draftKey={draftKey}
      disabled={false}
      running={false}
      sending={false}
      placeholder=""
      onSend={async () => true}
      onInterrupt={() => {}}
      onWithdrawQueued={noop}
      onResendQueued={noop}
      onSendQueuedNow={noop}
      onSwitchConfig={async () => true}
    />,
  );
}

describe("AgentComposer 预填", () => {
  it("输入框为空时填入预填文本；已有草稿时只追加，不覆盖", async () => {
    vi.spyOn(API, "getAgentModelOptions").mockResolvedValue({ direct_connections: [], provider_groups: [], favorites: [] });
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
    vi.spyOn(API, "getAgentModelOptions").mockResolvedValue({ direct_connections: [], provider_groups: [], favorites: [] });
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
