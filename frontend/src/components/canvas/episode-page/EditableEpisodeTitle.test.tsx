import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { EditableEpisodeTitle } from "./EditableEpisodeTitle";

describe("EditableEpisodeTitle", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("does not save on Enter while IME composition is active", () => {
    const onSave = vi.fn();
    render(<EditableEpisodeTitle title="原标题" canEdit onSave={onSave} />);

    fireEvent.click(screen.getByRole("button", { name: "编辑分集标题" }));
    const input = screen.getByRole("textbox", { name: "编辑分集标题" });
    fireEvent.change(input, { target: { value: "拼音确认中" } });
    fireEvent.keyDown(input, { key: "Enter", isComposing: true });

    expect(onSave).not.toHaveBeenCalled();
  });

  it("saves a cleared title as an empty string so the episode falls back to its derived name", async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    render(<EditableEpisodeTitle title="原标题" placeholder="第 2 集" canEdit onSave={onSave} />);

    fireEvent.click(screen.getByRole("button", { name: "编辑分集标题" }));
    const input = screen.getByRole("textbox", { name: "编辑分集标题" });
    fireEvent.change(input, { target: { value: "   " } });
    fireEvent.keyDown(input, { key: "Enter" });

    await waitFor(() => expect(onSave).toHaveBeenCalledWith(""));
  });
});
