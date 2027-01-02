import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import { TruncatedText } from "./TruncatedText";

function mockLayoutWidths(scrollWidth: number, clientWidth = 100) {
  const scrollSpy = vi.spyOn(HTMLElement.prototype, "scrollWidth", "get").mockReturnValue(scrollWidth);
  const clientSpy = vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(clientWidth);
  return { scrollSpy, clientSpy };
}

function queryTooltipPopup(): HTMLElement | null {
  return document.querySelector<HTMLElement>('[data-slot="tooltip-content"]');
}

describe("TruncatedText", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("does not read layout metrics eagerly on mount or open a tooltip when not truncated", async () => {
    const user = userEvent.setup();
    const { scrollSpy, clientSpy } = mockLayoutWidths(80, 100);

    render(
      <TooltipProvider>
        <TruncatedText text="Short label" />
      </TooltipProvider>,
    );

    const span = screen.getByText("Short label");
    expect(scrollSpy).not.toHaveBeenCalled();
    expect(clientSpy).not.toHaveBeenCalled();
    expect(span).not.toHaveAttribute("data-slot", "tooltip-trigger");

    await user.hover(span);
    expect(scrollSpy).toHaveBeenCalled();
    expect(queryTooltipPopup()).toBeNull();
  });

  it("lazily mounts and opens the tooltip on hover when truncated, and closes on unhover", async () => {
    const user = userEvent.setup();
    mockLayoutWidths(240, 100);

    render(
      <TooltipProvider>
        <TruncatedText text="Very long truncated model identifier" />
      </TooltipProvider>,
    );

    const initialSpan = screen.getByText("Very long truncated model identifier");
    expect(initialSpan).not.toHaveAttribute("data-slot", "tooltip-trigger");

    await user.hover(initialSpan);

    await waitFor(() => {
      const popup = queryTooltipPopup();
      expect(popup).not.toBeNull();
      expect(popup).toHaveTextContent("Very long truncated model identifier");
    });

    const triggerSpan = document.querySelector<HTMLElement>('[data-slot="tooltip-trigger"]')!;
    fireEvent.pointerLeave(triggerSpan);
    await waitFor(() => {
      expect(queryTooltipPopup()).toBeNull();
    });

    // Subsequent hover/unhover runs through Base UI's native hover state machine.
    await user.hover(triggerSpan);
    await waitFor(() => {
      expect(queryTooltipPopup()).toHaveTextContent("Very long truncated model identifier");
    });
    await user.unhover(triggerSpan);
    await waitFor(() => {
      expect(queryTooltipPopup()).toBeNull();
    });
  });

  it("opens on keyboard focus, preserves focus on the span, and dismisses cleanly on Escape", async () => {
    const user = userEvent.setup();
    mockLayoutWidths(240, 100);

    render(
      <TooltipProvider>
        <TruncatedText text="Keyboard accessible truncated label" />
      </TooltipProvider>,
    );

    const initialSpan = screen.getByText("Keyboard accessible truncated label");
    expect(initialSpan).toHaveAttribute("tabindex", "0");

    initialSpan.focus();
    fireEvent.focus(initialSpan);

    await waitFor(() => {
      const popup = queryTooltipPopup();
      expect(popup).not.toBeNull();
      expect(popup).toHaveTextContent("Keyboard accessible truncated label");
    });

    const mountedTrigger = document.querySelector<HTMLElement>('[data-slot="tooltip-trigger"]')!;
    expect(document.activeElement).toBe(mountedTrigger);

    await user.keyboard("{Escape}");
    await waitFor(() => {
      expect(queryTooltipPopup()).toBeNull();
    });
    expect(document.activeElement).toBe(mountedTrigger);
  });

  it("does not re-open when the element is no longer truncated after widening", async () => {
    const user = userEvent.setup();
    const { scrollSpy } = mockLayoutWidths(240, 100);

    render(
      <TooltipProvider>
        <TruncatedText text="Resizable label text" />
      </TooltipProvider>,
    );

    await user.hover(screen.getByText("Resizable label text"));
    await waitFor(() => {
      expect(queryTooltipPopup()).not.toBeNull();
    });

    const trigger = document.querySelector<HTMLElement>('[data-slot="tooltip-trigger"]')!;
    fireEvent.pointerLeave(trigger);
    await waitFor(() => {
      expect(queryTooltipPopup()).toBeNull();
    });

    scrollSpy.mockReturnValue(80);
    await user.hover(trigger);
    expect(queryTooltipPopup()).toBeNull();
  });

  it("omits tabIndex when focusable={false} while still showing tooltip on hover", async () => {
    const user = userEvent.setup();
    mockLayoutWidths(240, 100);

    render(
      <TooltipProvider>
        <button type="button">
          <TruncatedText text="Inside button truncated text" focusable={false} />
        </button>
      </TooltipProvider>,
    );

    const span = screen.getByText("Inside button truncated text");
    expect(span).not.toHaveAttribute("tabindex");

    await user.hover(span);
    await waitFor(() => {
      const popup = queryTooltipPopup();
      expect(popup).not.toBeNull();
      expect(popup).toHaveTextContent("Inside button truncated text");
    });
  });
});
