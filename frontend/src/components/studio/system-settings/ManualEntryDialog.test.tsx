import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import "@/i18n";
import { createDeferred } from "@/test/deferred";
import { API } from "@/api";
import { ManualEntryDialog } from "./ManualEntryDialog";

describe("ManualEntryDialog", () => {
  it("stops blocking confirm after switching media type away from a field left invalid", async () => {
    const user = userEvent.setup();
    vi.spyOn(API, "getNewEntryHints").mockResolvedValue({ existing: null, durations: null });
    const onConfirm = vi.fn();
    render(<ManualEntryDialog open onOpenChange={vi.fn()} initialName="relay-x" onConfirm={onConfirm} />);

    const dialog = await screen.findByRole("dialog", { name: "手动填写模型信息" });
    await user.type(within(dialog).getByLabelText("模型厂商"), "acme");
    await user.type(within(dialog).getByLabelText("「最大输出长度」的值"), "0");
    expect(within(dialog).getByRole("button", { name: "确定" })).toBeDisabled();

    await user.click(within(dialog).getByRole("button", { name: "图片" }));
    const confirm = within(dialog).getByRole("button", { name: "确定" });
    expect(confirm).toBeEnabled();
    await user.click(confirm);
    expect(onConfirm).toHaveBeenCalledWith(expect.objectContaining({ maker: "acme", name: "relay-x", media_type: "image" }));
  });

  it("keeps an invalid typed duration when the model's suggested durations arrive", async () => {
    const hints = createDeferred<Awaited<ReturnType<typeof API.getNewEntryHints>>>();
    vi.spyOn(API, "getNewEntryHints").mockReturnValue(hints.promise);
    render(<ManualEntryDialog open onOpenChange={vi.fn()} initialName="relay-x" mediaType="video" onConfirm={vi.fn()} />);
    fireEvent.change(screen.getByLabelText("模型厂商"), { target: { value: "acme" } });
    fireEvent.change(screen.getByLabelText("「可选时长」的值"), { target: { value: "8-2" } });

    await act(async () => hints.resolve({ existing: null, durations: [4, 8] }));
    expect(screen.getByLabelText("「可选时长」的值")).toHaveValue("8-2");
    expect(screen.getByRole("button", { name: "确定" })).toBeDisabled();
  });
});
