import { act, fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { PromptPreviewButton } from "./PromptPreviewButton";
import { createDeferred } from "@/test/deferred";
import type { RenderedPromptPreview } from "@/types";

vi.mock("@/utils/clipboard", () => ({ copyText: vi.fn(() => Promise.resolve()) }));

function rendered(overrides: Partial<RenderedPromptPreview> = {}): RenderedPromptPreview {
  return { text: "Style: Anime\n\n最终提示词", unavailable: null, is_text_form: false, warnings: [], ...overrides };
}


describe("PromptPreviewButton", () => {
  it("前置保存期间卸载后，不再打开或请求预览", async () => {
    const saved = createDeferred<boolean>();
    const load = vi.fn().mockResolvedValue(rendered());
    const { unmount } = render(<PromptPreviewButton title="分镜图最终提示词" load={load} saveFirst beforeOpen={() => saved.promise} />);
    fireEvent.click(screen.getByRole("button", { name: "保存并查看最终提示词" }));
    unmount();
    await act(async () => saved.resolve(true));
    expect(load).not.toHaveBeenCalled();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

});
