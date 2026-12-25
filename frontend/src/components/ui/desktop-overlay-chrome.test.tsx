import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AlertDialog, AlertDialogContent, AlertDialogTitle } from "./alert-dialog";
import { Dialog, DialogContent, DialogTitle } from "./dialog";
import { Sheet, SheetContent, SheetTitle } from "./sheet";

function installDesktop() {
  vi.stubGlobal("arcreelDesktop", {
    bridgeVersion: 1,
    os: "win32",
    capabilities: { windowChrome: true },
    window: { getChromeInsets: () => ({ left: 0, right: 138, height: 50 }) },
  });
}

afterEach(() => { vi.unstubAllGlobals(); });

describe.each(["web", "desktop"])("%s overlays", platform => {
  const desktop = platform === "desktop";
  const top = desktop ? "50px" : "";

  beforeEach(() => {
    if (desktop) installDesktop();
  });

  it.each([
    ["right", ["inset-y-0", "right-0", "h-full"], ["top-(--desktop-chrome-top)", "right-[8px]", "bottom-[8px]"]],
    ["left", ["inset-y-0", "left-0", "h-full"], ["top-(--desktop-chrome-top)", "left-[8px]", "bottom-[8px]"]],
    ["top", ["top-0", "inset-x-0"], ["top-(--desktop-chrome-top)", "inset-x-[8px]"]],
    ["bottom", ["bottom-0", "inset-x-0"], ["bottom-0", "max-h-[calc(100dvh-var(--desktop-chrome-top)-1rem)]"]],
  ] as const)("positions the %s sheet and preserves caller styles", async (side, flush, inset) => {
    render(
      <Sheet defaultOpen>
        <SheetContent side={side} style={{ width: 420 }}>
          <SheetTitle>历史记录</SheetTitle>
        </SheetContent>
      </Sheet>,
    );
    const sheet = await screen.findByRole("dialog", { name: "历史记录" });
    expect(sheet).toHaveStyle({ width: "420px" });
    expect(sheet.style.getPropertyValue("--desktop-chrome-top")).toBe(top);
    expect(sheet.dataset.desktopInset).toBe(desktop ? "true" : undefined);
    expect(sheet.dataset.side).toBe(side);
    const edges = desktop ? inset : flush;
    expect(sheet).toHaveClass(...edges.map(edge => `data-[side=${side}]:${edge}`));
  });

  it.each(["default", "viewer"] as const)("shares the titlebar inset with the %s dialog backdrop", async size => {
    render(
      <Dialog defaultOpen>
        <DialogContent size={size} style={{ width: 680 }}>
          <DialogTitle>预览</DialogTitle>
        </DialogContent>
      </Dialog>,
    );
    const dialog = await screen.findByRole("dialog", { name: "预览" });
    const overlay = document.querySelector<HTMLElement>('[data-slot="dialog-overlay"]');
    expect(dialog).toHaveStyle({ width: "680px" });
    expect(dialog.style.getPropertyValue("--desktop-chrome-top")).toBe(top);
    expect(overlay?.style.getPropertyValue("--desktop-chrome-top")).toBe(top);
    expect(dialog).toHaveClass("top-[calc(50%+var(--desktop-chrome-top,0px)/2)]");
    expect(dialog).toHaveAttribute("data-size", size);
    expect(dialog).toHaveClass(size === "viewer"
      ? "data-[size=viewer]:h-[calc(100dvh-var(--desktop-chrome-top,0px)-2rem)]"
      : "max-h-[calc(100dvh-var(--desktop-chrome-top,0px)-2rem)]");
    expect(screen.getByRole("button", { name: "关闭" })).toHaveAttribute("title", "关闭");
  });

  it("centers alerts in the available height without dropping caller styles", async () => {
    render(
      <AlertDialog defaultOpen>
        <AlertDialogContent style={{ width: 360 }}>
          <AlertDialogTitle>确认删除？</AlertDialogTitle>
        </AlertDialogContent>
      </AlertDialog>,
    );
    const alert = await screen.findByRole("alertdialog", { name: "确认删除？" });
    expect(alert).toHaveStyle({ width: "360px" });
    expect(alert.style.getPropertyValue("--desktop-chrome-top")).toBe(top);
    expect(alert).toHaveClass("top-[calc(50%+var(--desktop-chrome-top,0px)/2)]",
      "max-h-[calc(100dvh-var(--desktop-chrome-top,0px)-2rem)]");
  });
});

it("dismisses the desktop drawer with its own close button", async () => {
  installDesktop();
  const user = userEvent.setup();
  render(
    <Sheet defaultOpen>
      <SheetContent><SheetTitle>模型</SheetTitle></SheetContent>
    </Sheet>,
  );
  const sheet = await screen.findByRole("dialog", { name: "模型" });
  const close = screen.getByRole("button", { name: "关闭" });
  expect(close).toHaveAttribute("title", "关闭");
  await user.click(close);
  await waitFor(() => expect(sheet).not.toBeInTheDocument());
});
