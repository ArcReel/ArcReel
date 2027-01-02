import { useState } from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ConfirmDeleteDialog, useRetainedValue } from "./ConfirmDeleteDialog";

function deferred() {
  let resolve!: () => void;
  let reject!: (err: Error) => void;
  const promise = new Promise<void>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

describe("ConfirmDeleteDialog", () => {
  it("runs onConfirm, disables buttons with pendingLabel while in flight, and blocks dismissal", async () => {
    const user = userEvent.setup();
    const pending = deferred();
    const onClose = vi.fn();
    const onConfirm = vi.fn(() => pending.promise);

    render(
      <ConfirmDeleteDialog
        open
        title="撤销令牌"
        description="撤销后无法恢复"
        confirmLabel="撤销"
        pendingLabel="撤销中..."
        onClose={onClose}
        onConfirm={onConfirm}
      >
        <p>extra-note</p>
      </ConfirmDeleteDialog>,
    );

    const dialog = within(await screen.findByRole("alertdialog"));
    expect(dialog.getByRole("region", { name: "撤销令牌" })).toHaveAttribute("tabindex", "0");
    expect(dialog.getByText("extra-note")).toBeVisible();

    await user.click(dialog.getByRole("button", { name: "撤销" }));
    expect(onConfirm).toHaveBeenCalledTimes(1);
    expect(dialog.getByRole("button", { name: "撤销中..." })).toBeDisabled();
    expect(dialog.getByRole("button", { name: "取消" })).toBeDisabled();

    await user.keyboard("{Escape}");
    expect(onClose).not.toHaveBeenCalled();

    pending.resolve();
    await waitFor(() => expect(dialog.getByRole("button", { name: "撤销" })).toBeEnabled());
  });

  it("formats errors into role=alert and clears error on reopen", async () => {
    const user = userEvent.setup();
    const onConfirm = vi.fn(() => Promise.reject(new Error("boom")));

    function Harness() {
      const [item, setItem] = useState<string | null>("alpha");
      const shown = useRetainedValue(item);
      return (
        <>
          <button type="button" onClick={() => setItem("alpha")}>
            reopen
          </button>
          <span data-testid="retained">{shown}</span>
          <ConfirmDeleteDialog
            open={item !== null}
            title={`删除 ${shown ?? ""}`}
            description="确认删除"
            formatError={(err) => `失败：${(err as Error).message}`}
            onClose={() => setItem(null)}
            onConfirm={onConfirm}
          />
        </>
      );
    }

    render(<Harness />);
    const dialog = within(await screen.findByRole("alertdialog"));
    await user.click(dialog.getByRole("button", { name: "删除" }));
    expect(await dialog.findByRole("alert")).toHaveTextContent("失败：boom");

    await user.click(dialog.getByRole("button", { name: "取消" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
    expect(screen.getByTestId("retained")).toHaveTextContent("alpha");

    await user.click(screen.getByRole("button", { name: "reopen" }));
    const reopened = within(await screen.findByRole("alertdialog"));
    expect(reopened.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("respects confirmDisabled independently of pending cancel state", async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    const onConfirm = vi.fn(() => Promise.resolve());

    render(
      <ConfirmDeleteDialog
        open
        title="彻底删除"
        description="不可恢复"
        confirmDisabled
        onClose={onClose}
        onConfirm={onConfirm}
      />,
    );

    const dialog = within(await screen.findByRole("alertdialog"));
    expect(dialog.getByRole("button", { name: "删除" })).toBeDisabled();
    expect(dialog.getByRole("button", { name: "取消" })).toBeEnabled();

    await user.click(dialog.getByRole("button", { name: "取消" }));
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(onConfirm).not.toHaveBeenCalled();
  });
});
