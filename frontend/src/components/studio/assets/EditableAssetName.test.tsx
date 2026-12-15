import { seedTaskState } from "@/test/task-state";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { API, type AssetRenameResult } from "@/api";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { makeTask } from "@/test/factories";
import { EditableAssetName } from "./EditableAssetName";

function renameResult(overrides: Partial<AssetRenameResult> = {}): AssetRenameResult {
  return {
    success: true,
    dry_run: true,
    old_name: "李白",
    new_name: "青莲",
    episodes: 2,
    references: 5,
    files: 3,
    ...overrides,
  };
}

const title = (hidden: boolean) => <h2 hidden={hidden}>李白</h2>;

describe("EditableAssetName", () => {
  beforeEach(() => {
    useAppStore.setState(useAppStore.getInitialState(), true);
    vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");
  });

  afterEach(() => {
    seedTaskState({ tasks: [], optimisticMarks: new Map() });
  });

  it("rejects submission when the card starts its own write while the input is open", async () => {
    const renameSpy = vi.spyOn(API, "renameProjectAsset");
    const { rerender } = render(
      <EditableAssetName projectName="demo" name="李白" assetType="character" renderTitle={title} busy={false} />,
    );

    fireEvent.click(screen.getByRole("button", { name: "重命名" }));
    const input = screen.getByRole("textbox", { name: "重命名" });
    fireEvent.change(input, { target: { value: "青莲" } });

    rerender(<EditableAssetName projectName="demo" name="李白" assetType="character" renderTitle={title} busy />);
    await userEvent.type(input, "{Enter}");

    await waitFor(() =>
      expect(useAppStore.getState().toast).toMatchObject({
        text: "该资产正在生成中，请等生成结束后再重命名",
        tone: "info",
      }),
    );
    expect(renameSpy).not.toHaveBeenCalled();
  });

  it("disables the confirm button once the asset becomes busy after the dialog opens", async () => {
    const renameSpy = vi.spyOn(API, "renameProjectAsset").mockResolvedValueOnce(renameResult());
    const { rerender } = render(
      <EditableAssetName projectName="demo" name="李白" assetType="character" renderTitle={title} />,
    );

    fireEvent.click(screen.getByRole("button", { name: "重命名" }));
    fireEvent.change(screen.getByRole("textbox", { name: "重命名" }), { target: { value: "青莲" } });
    await userEvent.type(screen.getByRole("textbox", { name: "重命名" }), "{Enter}");
    const confirmButton = () => within(screen.getByRole("alertdialog")).getByRole("button", { name: "重命名" });
    await waitFor(() => expect(confirmButton()).toBeEnabled());

    rerender(<EditableAssetName projectName="demo" name="李白" assetType="character" renderTitle={title} busy />);
    expect(confirmButton()).toBeDisabled();

    rerender(<EditableAssetName projectName="demo" name="李白" assetType="character" renderTitle={title} />);
    expect(confirmButton()).toBeEnabled();
    act(() => {
      seedTaskState({
        tasks: [makeTask({ project_name: "demo", task_type: "character", resource_id: "李白", status: "running" })],
      });
    });
    expect(confirmButton()).toBeDisabled();
    expect(renameSpy).toHaveBeenCalledTimes(1);
  });
});
