import { startTransition, Suspense, use } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import userEvent from "@testing-library/user-event";
import { useProjectsStore } from "@/stores/projects-store";
import { createDeferred } from "@/test/deferred";
import { stubImageCanvas } from "@/test/imageCanvas";
import { makeNarrationSegment } from "@/test/factories";
import { agentApi } from "@/api/agent";
import { API, ApiRequestError } from "@/api";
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

  it.each(["picker", "drop", "paste"])("通过 %s 上传音视频，完成后只发送附件 ID", async (source) => {
    useProjectsStore.setState({ currentProjectName: "demo" });
    useAssistantStore.setState({ currentSessionId: "s" });
    const send = vi.fn().mockResolvedValue(true);
    const file = source === "drop" ? new File(["video"], "shot.mp4", { type: "video/mp4" })
      : new File(["audio"], "take.wav", { type: "audio/wav" });
    const pending = createDeferred<Awaited<ReturnType<typeof agentApi.uploadAssistantMedia>>>();
    const upload = vi.spyOn(agentApi, "uploadAssistantMedia").mockImplementation((_p, _s, _f, _signal, progress) => {
      progress(40);
      return pending.promise;
    });
    render(composer("demo:s", null, send));
    const input = screen.getByRole("combobox", { name: "Agent 输入" });
    if (source === "paste") fireEvent.paste(input, { clipboardData: { items: [{ type: file.type, getAsFile: () => file }] } });
    if (source === "drop") fireEvent.drop(input, { dataTransfer: { files: [file] } });
    if (source === "picker") fireEvent.change(screen.getByLabelText("上传图片、音频或视频"), { target: { files: [file] } });
    expect(upload).toHaveBeenCalledWith("demo", "s", file, expect.any(AbortSignal), expect.any(Function));
    expect(screen.getByRole("progressbar")).toHaveValue(40);
    fireEvent.keyDown(input, { key: "Enter" });
    expect(send).not.toHaveBeenCalled();
    await act(async () => pending.resolve({
      attachment_id: "ref", kind: source === "drop" ? "video" : "audio", name: file.name,
      media_type: file.type, size_bytes: file.size, relative_path: "media", url: "/preview",
    }));
    expect(screen.getByRole("button", { name: "预览 " + file.name })).toBeEnabled();
    await act(async () => { fireEvent.keyDown(input, { key: "Enter" }); });
    expect(send).toHaveBeenCalledWith("", [{ attachment_id: "ref" }]);
    expect(screen.queryByText(file.name)).not.toBeInTheDocument();
  });

  it("上传失败显示文件名，切换会话取消未完成的上传", async () => {
    useProjectsStore.setState({ currentProjectName: "demo" });
    const upload = vi.spyOn(agentApi, "uploadAssistantMedia")
      .mockRejectedValueOnce(new ApiRequestError("格式不支持", undefined, 415))
      .mockReturnValueOnce(createDeferred<never>().promise);
    const view = renderComposer();
    const add = () => fireEvent.change(screen.getByLabelText("上传图片、音频或视频"), {
      target: { files: [new File(["clip"], "draft.mp4", { type: "video/mp4" })] },
    });
    add();
    expect(await screen.findByRole("alert")).toHaveTextContent(/draft\.mp4.*格式不支持/);
    add();
    view.rerender(composer("demo:other"));
    expect(upload.mock.calls[1][3].aborted).toBe(true);
    expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
  });

  it("挂起的草稿切换不会取消当前上传或丢弃图片，提交切换后才清理附件", async () => {
    const canvas = stubImageCanvas();
    try {
      useProjectsStore.setState({ currentProjectName: "demo" });
      const upload = vi.spyOn(agentApi, "uploadAssistantMedia").mockReturnValue(createDeferred<never>().promise);
      const ready = createDeferred<void>();
      function WaitForDraft() {
        use(ready.promise);
        return null;
      }
      const view = (key: string) => (
        <Suspense fallback="切换中">
          {composer(key)}
          {key === "next" && <WaitForDraft />}
        </Suspense>
      );
      const { rerender } = render(view("first"));
      const input = screen.getByRole("combobox", { name: "Agent 输入" });
      fireEvent.change(screen.getByLabelText("上传图片、音频或视频"), { target: { files: [
        new File(["clip"], "draft.mp4", { type: "video/mp4" }),
        new File(["img"], "draft.png", { type: "image/png" }),
      ] } });
      const signal = upload.mock.calls[0][3];
      await act(async () => { startTransition(() => rerender(view("next"))); });
      expect(signal.aborted).toBe(false);
      await act(() => canvas.decodes[0].finish({ width: 8, height: 8 }));
      expect(screen.getByRole("button", { name: "移除图片附件 1" })).toBeVisible();
      await act(async () => ready.resolve());
      expect(signal.aborted).toBe(true);
      expect(screen.getByRole("combobox", { name: "Agent 输入" })).toBe(input);
      expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "移除图片附件 1" })).not.toBeInTheDocument();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it.each([undefined, "[instructions]"])("选择 /compact 后按回车只发送一次，参数提示为 %s", async (hint) => {
    useAssistantStore.setState({ currentSessionId: "s", skills: [
      { name: "compact", kind: "command", scope: "engine", description: "", path: "", argument_hint: hint },
    ] });
    const user = userEvent.setup();
    const send = vi.fn().mockResolvedValue(true);
    render(composer("demo:s", null, send));
    const input = screen.getByRole("combobox", { name: "Agent 输入" });
    await user.type(input, "/com");
    expect(await screen.findByText("/compact")).toBeInTheDocument();
    await user.keyboard("{Enter}");
    expect(input).toHaveValue("/compact ");
    expect(input).toHaveAttribute("aria-expanded", "false");
    await user.keyboard("{Enter}");
    expect(send).toHaveBeenCalledExactlyOnceWith("/compact", undefined);
  });

  it("草稿中有引用时隐藏会话指令，仍可选择技能", async () => {
    useAssistantStore.setState({ currentSessionId: "s", skills: [
      { name: "compact", kind: "command", scope: "engine", description: "", path: "" },
      { name: "inspect", kind: "skill", scope: "engine", description: "", path: "" },
    ] });
    useAssistantStore.getState().setComposerReference("demo:s", { kind: "episode", episode_id: 1 });
    renderComposer("demo:s");
    fireEvent.change(screen.getByRole("combobox", { name: "Agent 输入" }), { target: { value: "/" } });
    expect(await screen.findByText("/inspect")).toBeInTheDocument();
    expect(screen.queryByText("/compact")).not.toBeInTheDocument();
  });

  it("附图时只显示技能，移除图片后恢复会话指令", async () => {
    const canvas = stubImageCanvas();
    try {
      useAssistantStore.setState({ currentSessionId: "s", skills: [
        { name: "compact", kind: "command", scope: "engine", description: "", path: "" },
        { name: "inspect", kind: "skill", scope: "engine", description: "", path: "" },
      ] });
      renderComposer("demo:s");
      const input = screen.getByRole("combobox", { name: "Agent 输入" });
      const file = new File(["img"], "image.png", { type: "image/png" });
      fireEvent.paste(input, { clipboardData: { items: [{ type: file.type, getAsFile: () => file }] } });
      await act(() => canvas.decodes[0].finish({ width: 8, height: 8 }));
      fireEvent.change(input, { target: { value: "/" } });
      expect(await screen.findByText("/inspect")).toBeInTheDocument();
      expect(screen.queryByText("/compact")).not.toBeInTheDocument();
      fireEvent.click(screen.getByRole("button", { name: "移除图片附件 1" }));
      fireEvent.change(input, { target: { value: "/com" } });
      expect(await screen.findByText("/compact")).toBeInTheDocument();
    } finally {
      vi.unstubAllGlobals();
    }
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
        title: "Demo", content_mode: "narration", style: "", episodes: [{ episode: 8, title: "雨夜", script_file: "E1.json" }],
        characters: { Alice: { description: "" } }, scenes: { Park: { description: "" } },
        props: { Pen: { description: "" } }, products: { Tea: { description: "" } },
      },
      currentScripts: { "E1.json": { episode: 8, title: "雨夜", content_mode: "narration", novel: { title: "", chapter: "" }, segments: [makeNarrationSegment({ segment_id: "S1", novel_text: "出发" })] } },
    });
    const send = vi.fn().mockResolvedValue(true);
    render(composer("demo:s", { kind: "shot", episode_id: 8, shot_id: "S1" }, send));
    const input = screen.getByRole("combobox", { name: "Agent 输入" });
    await user.type(input, "修改@");
    expect(await screen.findAllByRole("option")).toHaveLength(6);
    expect(screen.getByRole("option", { selected: true })).toHaveTextContent(/第 1 集.*S1.*当前视图/);
    await user.keyboard("{ArrowDown}");
    expect(screen.getByRole("option", { selected: true })).toHaveTextContent(/第 1 集.*雨夜/);
    await user.keyboard("{ArrowUp}{Enter}");
    expect(input).toHaveValue("修改");
    expect(screen.getByTestId("studio-agent-draft-ref")).toHaveTextContent("第 1 集 · 镜头 S1");
    expect(useAssistantStore.getState().composerDrafts["demo:s"].references).toContainEqual({ kind: "shot", episode_id: 8, shot_id: "S1" });
    await user.keyboard("@ali");
    expect(await screen.findAllByRole("option")).toHaveLength(1);
    await user.keyboard("{Enter}");
    expect(screen.getAllByTestId("studio-agent-draft-ref")).toHaveLength(2);
    await user.click(screen.getByRole("button", { name: "添加附件或引用" }));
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
    await user.click(screen.getByRole("button", { name: "添加附件或引用" }));
    await user.click(await screen.findByRole("menuitem", { name: "引用项目内容" }));
    await user.click(await screen.findByRole("option", { name: /Park/ }));
    expect(input).toHaveValue("修改 雨夜");
    await user.clear(input);
    await user.type(input, "改成雨夜{Enter}");
    expect(send).toHaveBeenCalledWith("改成雨夜", undefined);
  });

  it.each(["Enter", "button"])("只在目标草稿就绪后聚焦末尾，通过 %s 发送一次", async method => {
    const user = userEvent.setup();
    const send = vi.fn().mockResolvedValue(true);
    const key = "demo:draft";
    const prompt = "拆分镜头\n请只拆分以下选段：\n雨落。\n\n天晴。";
    const reference = { kind: "episode", episode_id: 1 } as const;
    const store = useAssistantStore.getState();
    store.setComposerDraft(key, "保留对白  ");
    const view = render(composer("demo:other"));
    const input = screen.getByRole<HTMLTextAreaElement>("combobox", { name: "Agent 输入" });
    act(() => store.prefillComposerDraft(key, prompt, { reference }));
    expect(input).toHaveValue("");
    expect(input).not.toHaveFocus();
    view.rerender(composer(key, null, send));
    const expected = "保留对白\n" + prompt;
    expect(input).toHaveValue(expected);
    await waitFor(() => expect(input).toHaveFocus());
    input.setSelectionRange(0, 2);
    input.blur();
    act(() => store.prefillComposerDraft(key, prompt, { reference }));
    await waitFor(() => expect(input).toHaveFocus());
    expect(input).toHaveValue(expected);
    expect([input.selectionStart, input.selectionEnd]).toEqual([expected.length, expected.length]);
    fireEvent.compositionStart(input);
    fireEvent.keyDown(input, { key: "Enter" });
    fireEvent.compositionEnd(input);
    if (method === "button") await user.keyboard("{Shift>}{Enter}{/Shift}节奏快些");
    const finalText = method === "Enter" ? expected : expected + "\n节奏快些";
    expect(input).toHaveValue(finalText);
    expect(send).not.toHaveBeenCalled();
    if (method === "Enter") await user.keyboard("{Enter}");
    else await user.click(screen.getByRole("button", { name: "发送消息" }));
    expect(send).toHaveBeenCalledExactlyOnceWith(finalText, undefined);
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
