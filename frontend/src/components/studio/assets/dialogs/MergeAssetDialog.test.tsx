import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { API } from "@/api";
import { useProjectsStore } from "@/stores/projects-store";
import { MergeAssetDialog } from "./MergeAssetDialog";

afterEach(() => {
  vi.restoreAllMocks();
  useProjectsStore.setState(useProjectsStore.getInitialState(), true);
});

it("previews and merges a scene as a variant without character dialogue or voice settings", async () => {
  useProjectsStore.setState({ currentProjectData: {
    title: "Demo", content_mode: "drama", style: "", episodes: [], characters: {},
    scenes: { 夜景: { description: "月光" }, 客厅: { description: "" } },
  } });
  vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");
  const merge = vi.spyOn(API, "mergeProjectAsset").mockResolvedValue({
    success: true, dry_run: true, source: "夜景", target: "客厅", as_derivative: true, aliases_added: [],
    derivative_created: "夜景", derivatives_moved: [], derivatives_folded: [], references: 0, episodes: [],
  });
  render(<MergeAssetDialog open onOpenChange={vi.fn()} projectName="demo" assetType="scene" name="夜景" description="月光" />);
  expect(screen.getByRole("alertdialog")).not.toHaveTextContent(/造型|台词|声音/);
  expect(screen.getByText("并为基础场景")).toBeVisible();
  await userEvent.click(screen.getByText("并为变体"));
  await userEvent.click(screen.getByRole("combobox", { name: "保留方" }));
  await userEvent.click(await screen.findByRole("option", { name: "客厅" }));
  expect(await screen.findByText("新建变体「夜景」，设定图待生成。")).toBeVisible();
  expect(merge).toHaveBeenCalledWith("demo", "scene", "夜景", "客厅", expect.objectContaining({ asDerivative: true, dryRun: true }));
  await userEvent.click(screen.getByRole("button", { name: "并入" }));
  expect(merge).toHaveBeenLastCalledWith("demo", "scene", "夜景", "客厅", { asDerivative: true });
});
