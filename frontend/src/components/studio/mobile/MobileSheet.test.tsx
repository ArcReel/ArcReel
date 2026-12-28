import { useState } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { MobileSheet } from "./MobileSheet";

function Editor({ keepMounted = false }: { keepMounted?: boolean }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button onClick={() => setOpen(true)}>Edit</button>
      <MobileSheet side="bottom" open={open} onOpenChange={setOpen} aria-label="Editor" keepMounted={keepMounted}>
        <input aria-label="Draft" />
      </MobileSheet>
    </>
  );
}

describe("MobileSheet", () => {
  it("opens a modal and unmounts it on a scrim tap", async () => {
    const user = userEvent.setup();
    render(<Editor />);
    expect(screen.queryByLabelText("Draft")).not.toBeInTheDocument();
    await user.click(screen.getByText("Edit"));
    const dialog = await screen.findByRole("dialog", { name: "Editor" });
    expect(dialog).toHaveAttribute("aria-modal", "true");
    await user.click(document.querySelector(".sg-mobile-scrim")!);
    await waitFor(() => expect(dialog).not.toBeInTheDocument());
  });

  it("keeps the draft inert and hidden after Escape and restores it on reopen", async () => {
    const user = userEvent.setup();
    render(<Editor keepMounted />);
    await user.click(screen.getByText("Edit"));
    const dialog = await screen.findByRole("dialog", { name: "Editor" });
    await user.type(screen.getByLabelText("Draft"), "scene 1");
    await user.keyboard("{Escape}");
    expect(dialog).toHaveAttribute("inert");
    expect(dialog).toHaveAttribute("aria-hidden", "true");
    await user.click(await screen.findByRole("button", { name: "Edit" }));
    expect(await screen.findByRole("textbox")).toHaveValue("scene 1");
    expect(dialog).not.toHaveAttribute("inert");
  });

  it("settles a short pull but dismisses a flick over the same distance", async () => {
    const onOpenChange = vi.fn();
    render(<MobileSheet side="bottom" open onOpenChange={onOpenChange} aria-label="Details">Content</MobileSheet>);
    const dialog = await screen.findByRole("dialog");
    const grip = dialog.querySelector('[data-slot="mobile-sheet-handle"]')!;
    Object.defineProperties(dialog, {
      setPointerCapture: { value: vi.fn() },
      offsetHeight: { value: 400 },
    });
    function send(type: string, clientY: number, timeStamp: number) {
      const event = new PointerEvent(type, { bubbles: true, pointerId: 1, isPrimary: true, clientY });
      Object.defineProperty(event, "timeStamp", { value: timeStamp });
      fireEvent(grip, event);
    }

    send("pointerdown", 0, 10);
    send("pointermove", 40, 500);
    expect(document.querySelector(".sg-mobile-scrim")).toHaveStyle({ opacity: "0.9" });
    send("pointerup", 40, 600);
    expect(onOpenChange).not.toHaveBeenCalled();

    send("pointerdown", 0, 700);
    send("pointermove", 40, 780);
    send("pointerup", 40, 800);
    expect(onOpenChange).toHaveBeenCalledExactlyOnceWith(false);
  });

  it.each(["bottom", "left"] as const)("dismisses the %s panel only on a completed swipe in the closing direction", async side => {
    const onOpenChange = vi.fn();
    render(<MobileSheet side={side} open onOpenChange={onOpenChange} aria-label="Details">Content</MobileSheet>);
    const dialog = await screen.findByRole("dialog");
    const grip = side === "bottom" ? dialog.querySelector('[data-slot="mobile-sheet-handle"]')! : dialog;
    Object.defineProperty(dialog, "setPointerCapture", { value: vi.fn() });
    const point = (distance: number) => ({
      pointerId: 1, pointerType: "touch", isPrimary: true, button: 0,
      clientX: side === "left" ? 240 - distance : 100,
      clientY: side === "bottom" ? 240 + distance : 100,
    });

    fireEvent.pointerDown(grip, point(0));
    fireEvent.pointerMove(grip, point(-160));
    fireEvent.pointerUp(grip, point(-160));
    fireEvent.pointerDown(grip, point(0));
    fireEvent.pointerMove(grip, point(160));
    fireEvent.pointerCancel(grip, point(160));
    expect(onOpenChange).not.toHaveBeenCalled();

    fireEvent.pointerDown(grip, point(0));
    fireEvent.pointerMove(grip, point(160));
    fireEvent.pointerUp(grip, { ...point(0), pointerId: 2, isPrimary: false });
    fireEvent.pointerUp(grip, point(160));
    expect(onOpenChange).toHaveBeenCalledExactlyOnceWith(false);
  });
});
