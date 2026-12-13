import { act, fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { useAssistantStore } from "@/stores/assistant-store";
import type { QueuedMessage } from "@/types";
import { QueuedMessageTray } from "./QueuedMessageTray";

function tray() {
  const message: QueuedMessage = { id: "q", state: "queued", revision: 1, content: [{ type: "text", text: "原文" }] };
  useAssistantStore.setState({ queuedMessages: [message], interrupting: false });
  const action = vi.fn().mockResolvedValue(true);
  render(<QueuedMessageTray running supportsSteer questionPending={false} onQueueAction={action} />);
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

it("等待中断时不能插话", () => {
  tray();
  const steer = screen.getByRole("button", { name: "插话" });
  expect(steer).toBeEnabled();
  act(() => useAssistantStore.getState().setInterrupting(true));
  expect(steer).toBeDisabled();
});
