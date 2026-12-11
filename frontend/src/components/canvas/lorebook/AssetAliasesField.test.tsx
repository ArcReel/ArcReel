import { seedTaskState } from "@/test/task-state";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { API } from "@/api";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { AssetAliasesField } from "./AssetAliasesField";

describe("AssetAliasesField", () => {
  beforeEach(() => useAppStore.setState(useAppStore.getInitialState(), true));
  afterEach(() => { vi.restoreAllMocks(); seedTaskState({ tasks: [], optimisticMarks: new Map() }); });


  it("offers no undo when the project was switched away before the removal synced", async () => {
    const user = userEvent.setup();
    vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("cancelled");
    vi.spyOn(API, "updateProjectScene").mockResolvedValue({ success: true });
    render(<AssetAliasesField projectName="p" name="村口" assetType="scene" aliases={["村头", "槐树下"]} />);

    await user.click(screen.getByRole("button", { name: "删除别名「村头」" }));

    await waitFor(() => expect(API.updateProjectScene).toHaveBeenCalled());
    await waitFor(() => expect(screen.getByRole("button", { name: "删除别名「村头」" })).toBeEnabled());
    expect(useAppStore.getState().toast).toBeNull();
  });
});
