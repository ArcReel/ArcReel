import { act, fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { useAssistantStore } from "@/stores/assistant-store";
import type { QueuedMessage } from "@/types";
import { AgentQueuedTray } from "./AgentQueuedTray";

function tray() {
  const message: QueuedMessage = { id: "q", state: "queued", revision: 1, content: [{ type: "text", text: "原文" }] };
  useAssistantStore.setState({ queuedMessages: [message], interrupting: false });
  const action = vi.fn().mockResolvedValue(true);
  render(<AgentQueuedTray running supportsSteer questionPending={false} onQueueAction={action} />);
  return { message, action };
}

it("另一窗口编辑后必须重新确认删除", async () => {
  const { message, action } = tray();
  const open = () => fireEvent.click(screen.getByRole("button", { name: "删除" }));
  open();
  const changed: QueuedMessage = { ...message, revision: 2, content: [{ type: "text", text: "改写" }] };
  act(() => useAssistantStore.getState().upsertQueuedMessage(changed));
  expect(screen.queryByRole("button", { name: "确认删除" })).not.toBeInTheDocument();
  open();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "确认删除" })); });
  expect(action).toHaveBeenCalledWith(changed, "delete");
});

it.each(["/compact", "  /COMPACT\nkeep notes "])("排队的 %s 不允许插话，带图消息仍可插话", (text) => {
  const { message } = tray();
  const content: QueuedMessage["content"] = [{ type: "text", text }];
  act(() => useAssistantStore.getState().upsertQueuedMessage({ ...message, content }));
  expect(screen.queryByRole("button", { name: "插话" })).not.toBeInTheDocument();
  act(() => useAssistantStore.getState().upsertQueuedMessage({
    ...message, content: [...content, { type: "image", source: { type: "base64", media_type: "image/png", data: "AAAA" } }],
  }));
  expect(screen.getByRole("button", { name: "插话" })).toBeEnabled();
});

it("排队编辑保留未修改的技能，删除后重新输入相同文字不恢复调用", async () => {
  const { message, action } = tray();
  const queued: QueuedMessage = {
    ...message, content: [{ type: "text", text: "/demo /next" }],
    skill_refs: [{ skill_id: "a", start: 0, end: 5 }, { skill_id: "b", start: 6, end: 11 }],
  };
  act(() => useAssistantStore.getState().upsertQueuedMessage(queued));
  fireEvent.click(screen.getByRole("button", { name: "编辑" }));
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "/next", selectionStart: 0, selectionEnd: 0 } });
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "use /demo /next" } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "保存" })); });
  expect(action).toHaveBeenCalledWith(queued, {
    text: "use /demo /next", images: [], skill_refs: [{ skill_id: "b", start: 10, end: 15 }],
  });
});

it("等待中断时不能插话", () => {
  tray();
  const steer = screen.getByRole("button", { name: "插话" });
  expect(steer).toBeEnabled();
  act(() => useAssistantStore.getState().setInterrupting(true));
  expect(steer).toBeDisabled();
});

it("取消改写保留原消息，保存时提交当前排队版本", async () => {
  const { message, action } = tray();
  const edit = () => fireEvent.click(screen.getByRole("button", { name: "编辑" }));
  edit();
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "放弃" } });
  fireEvent.click(screen.getByRole("button", { name: "取消" }));
  expect(action).not.toHaveBeenCalled();
  edit();
  expect(screen.getByRole("textbox")).toHaveValue("原文");
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "换个角度" } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "保存" })); });
  expect(action).toHaveBeenCalledWith(message, { text: "换个角度", images: [] });
});

it("Codex 带参数的 /compact 可插话", () => {
  const { message } = tray();
  const state = useAssistantStore.getState();
  act(() => {
    state.setSessionConfig({ ...state.sessionConfig!, engine_kind: "codex" });
    state.upsertQueuedMessage({ ...message, content: [{ type: "text", text: "/compact 保留分镜表" }] });
  });
  expect(screen.getByRole("button", { name: "插话" })).toBeEnabled();
  act(() => state.setSessionConfig(state.sessionConfig));
});

it("排队消息可预览音视频，编辑时只移除选中的附件", async () => {
  const { message, action } = tray();
  const content: QueuedMessage["content"] = (["audio", "video"] as const).map(type => ({
    type, name: type, attachment_id: type, media_type: type + "/mp4", size_bytes: 123, relative_path: "media.mp4", url: "/preview",
  }));
  const queued = { ...message, content };
  act(() => useAssistantStore.getState().upsertQueuedMessage(queued));
  for (const name of ["audio", "video"]) expect(screen.getByRole("button", { name: "预览 " + name })).toBeEnabled();
  fireEvent.click(screen.getByRole("button", { name: "编辑" }));
  fireEvent.click(screen.getByRole("button", { name: "移除 audio" }));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "保存" })); });
  expect(action).toHaveBeenCalledWith(queued, { text: "", images: [], attachments: [{ attachment_id: "video" }] });
});
