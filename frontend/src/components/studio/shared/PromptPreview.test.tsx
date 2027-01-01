import { act, fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { PromptPreview } from "./PromptPreview";
import { createDeferred } from "@/test/deferred";
describe("PromptPreview", () => {
  it("前置保存期间卸载后不再请求预览", async () => {
    const saved = createDeferred<boolean>();
    const load = vi.fn();
    const { unmount } = render(<PromptPreview title="分镜图最终提示词" load={load} saveFirst beforeOpen={() => saved.promise} />);
    fireEvent.click(screen.getByRole("button", { name: "保存并查看最终提示词" }));
    unmount();
    await act(async () => saved.resolve(true));
    expect(load).not.toHaveBeenCalled();
  });
});
