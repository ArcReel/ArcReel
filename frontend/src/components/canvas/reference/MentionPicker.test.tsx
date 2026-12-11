import { describe, it, expect, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MentionPicker } from "./MentionPicker";

const CANDIDATES = {
  character: [
    { name: "主角", imagePath: null },
    { name: "张三", imagePath: "/files/characters/zs.png" },
  ],
  scene: [{ name: "酒馆", imagePath: null }],
  prop: [{ name: "长剑", imagePath: null }],
};

describe("MentionPicker", () => {

  it("matches a candidate whose stored name and typed query differ in NFC/NFD form", () => {
    const nameNfd = "Hiếu".normalize("NFD");
    const queryNfc = "Hiếu".normalize("NFC");
    expect(nameNfd).not.toBe(queryNfc);
    const altCandidates = {
      character: [{ name: nameNfd, imagePath: null }],
      scene: [],
      prop: [],
    };
    render(
      <MentionPicker
        open
        query={queryNfc}
        candidates={altCandidates}
        onSelect={vi.fn()}
        onClose={vi.fn()}
      />,
    );
    expect(screen.getByText(nameNfd)).toBeInTheDocument();
  });

  it("supports ArrowDown/ArrowUp/Enter keyboard navigation", async () => {
    const user = userEvent.setup();
    const onSelect = vi.fn();
    render(
      <MentionPicker
        open
        query=""
        candidates={CANDIDATES}
        onSelect={onSelect}
        onClose={vi.fn()}
      />,
    );
    await user.keyboard("{ArrowDown}{ArrowDown}");
    await user.keyboard("{Enter}");
    expect(onSelect).toHaveBeenCalledWith({ type: "scene", name: "酒馆" });
  });

  it("Shift+Tab does not trigger selection nor preventDefault (keeps a11y focus reversal)", () => {
    const onSelect = vi.fn();
    const onClose = vi.fn();
    render(
      <MentionPicker
        open
        query=""
        candidates={CANDIDATES}
        onSelect={onSelect}
        onClose={onClose}
      />,
    );
    const event = new KeyboardEvent("keydown", { key: "Tab", shiftKey: true, cancelable: true });
    window.dispatchEvent(event);
    expect(onSelect).not.toHaveBeenCalled();
    expect(event.defaultPrevented).toBe(false);

    const tabEvent = new KeyboardEvent("keydown", { key: "Tab", cancelable: true });
    window.dispatchEvent(tabEvent);
    expect(onSelect).toHaveBeenCalled();
    expect(tabEvent.defaultPrevented).toBe(true);
  });
});
