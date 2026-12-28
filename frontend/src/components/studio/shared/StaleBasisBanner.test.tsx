import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { createDeferred } from "@/test/deferred";
import type { StaleBasisDiff } from "@/types";
import { StaleBasisBanner } from "./StaleBasisBanner";

const diff: StaleBasisDiff = {
  previous_text: "清晨，港口停着一艘白色帆船。",
  current_text: "清晨，港口停着一艘红色帆船。",
  reasons: ["style_changed", "description_changed"],
  snapshot: "versions/harbor.png",
  keep_token: "seen",
};
const props = { project: "demo", name: "港口", disabled: false, dirty: false, diff, onKeep: vi.fn() };
const toggle = () => screen.getByRole("button", { name: "查看改动" });
const keep = () => screen.getByRole("button", { name: "沿用旧图" });

it("reveals a single inline phrase replacement and only opens the full image on request", async () => {
  render(<StaleBasisBanner {...props} />);
  expect(screen.getByText("画风已改 · 描述已改")).toBeVisible();
  expect(toggle()).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByRole("img")).not.toBeInTheDocument();
  expect(screen.queryByText("红色")).not.toBeInTheDocument();
  fireEvent.click(toggle());
  expect(toggle()).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByRole("deletion")).toHaveTextContent("白色");
  expect(screen.getByRole("insertion")).toHaveTextContent("红色");
  expect(screen.getByText(/清晨/)).toHaveTextContent("清晨，港口停着一艘白色红色帆船。");
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(screen.getByRole("img")).toHaveAttribute("src", expect.stringContaining("versions/harbor.png?v=seen&w="));
  fireEvent.click(screen.getByRole("button", { name: /查看大图/ }));
  const dialog = within(await screen.findByRole("dialog"));
  expect(dialog.getByRole("img")).toHaveAttribute("src", expect.stringMatching(/harbor.png\?v=seen$/));
  expect(dialog.queryByText("红色")).not.toBeInTheDocument();
  fireEvent.click(dialog.getByRole("button", { name: "关闭" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  expect(toggle()).toHaveAttribute("aria-expanded", "true");
  fireEvent.click(toggle());
  expect(screen.queryByRole("insertion")).not.toBeInTheDocument();
});

it.each([null, "", "   ", "城市上空"])("stacks missing or extensively rewritten descriptions (%s) without a snapshot or keep token", (previous_text) => {
  render(<StaleBasisBanner {...props} diff={{ ...diff, previous_text, snapshot: null, keep_token: null }} />);
  fireEvent.click(toggle());
  expect(screen.getByText("生成时的描述")).toBeVisible();
  expect(screen.getByText(previous_text?.trim() || "—")).toBeVisible();
  expect(screen.getByText("当前已保存描述")).toBeVisible();
  expect(screen.getByText(diff.current_text!)).toBeVisible();
  expect(screen.queryByRole("deletion")).not.toBeInTheDocument();
  expect(screen.queryByRole("img")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "沿用旧图" })).not.toBeInTheDocument();
});

it("keeps exactly 75% churn inline and stacks larger edits", () => {
  const view = render(<StaleBasisBanner {...props} diff={{ ...diff, previous_text: "a b c d", current_text: "a x y z" }} />);
  fireEvent.click(toggle());
  expect(screen.getAllByRole("insertion").length).toBeGreaterThan(0);
  view.rerender(<StaleBasisBanner {...props} diff={{ ...diff, previous_text: "a b c d", current_text: "a x y z e" }} />);
  expect(screen.getByText("当前已保存描述")).toBeVisible();
});

it.each(["style_changed", "reference_changed"] as const)("explains %s without repeating unchanged text", (reason) => {
  render(<StaleBasisBanner {...props} diff={{ ...diff, previous_text: diff.current_text, reasons: [reason] }} />);
  fireEvent.click(toggle());
  expect(screen.getByText(reason === "style_changed" ? "描述未改，画风已改。" : "描述未改，上游参考图已改。")).toBeVisible();
  expect(screen.queryByText(diff.current_text!)).not.toBeInTheDocument();
});

it("keeps the saved comparison accessible during draft edits and other writes", () => {
  const onKeep = vi.fn();
  const view = render(<StaleBasisBanner {...props} dirty onKeep={onKeep} />);
  expect(keep()).toBeDisabled();
  expect(keep()).toHaveAttribute("title", "请先保存修改");
  expect(keep()).toHaveAccessibleDescription("请先保存修改");
  fireEvent.click(toggle());
  expect(keep()).toHaveAccessibleDescription("下方还有未保存的草稿修改，保存后可沿用或重新生成");
  expect(screen.getByRole("insertion")).toHaveTextContent("红色");
  view.rerender(<StaleBasisBanner {...props} disabled onKeep={onKeep} />);
  expect(keep()).toBeDisabled();
  expect(toggle()).toBeEnabled();
  fireEvent.click(keep());
  expect(onKeep).not.toHaveBeenCalled();
});

it("prevents duplicate keeps, preserves the comparison on failure and collapses on success", async () => {
  const pending = createDeferred<boolean>();
  const onKeep = vi.fn().mockReturnValueOnce(pending.promise).mockResolvedValue(true);
  render(<StaleBasisBanner {...props} onKeep={onKeep} />);
  fireEvent.click(toggle());
  fireEvent.click(keep());
  expect(keep()).toBeDisabled();
  fireEvent.click(keep());
  expect(onKeep).toHaveBeenCalledExactlyOnceWith("seen");
  pending.resolve(false);
  await waitFor(() => expect(keep()).toBeEnabled());
  expect(toggle()).toHaveAttribute("aria-expanded", "true");
  fireEvent.click(keep());
  await waitFor(() => expect(toggle()).toHaveAttribute("aria-expanded", "false"));
  expect(onKeep).toHaveBeenCalledTimes(2);
});
