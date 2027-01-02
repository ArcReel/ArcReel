import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { API } from "@/api";
import { apiTransport } from "@/api/transport";
import { seedTasks } from "@/test/task-state";
import { useTasksStore } from "@/stores/tasks-store";
import { AssetViewsStrip } from "./AssetViewsStrip";

const owner = { projectName: "Demo", name: "A & B", derivative: "closeup" };

afterEach(() => {
  seedTasks([]);
  vi.restoreAllMocks();
});

it("没有主图时展示三个空位，仍可上传", async () => {
  render(<AssetViewsStrip {...owner} busy={false} hasPrimary={false} />);
  expect(screen.getByTestId("asset-views-generate-pack")).toBeDisabled();
  expect(screen.getByText(/先生成或上传当前造型/)).toBeVisible();
  for (const slot of ["closeup", "side", "back"]) expect(screen.getByTestId("asset-view-slot-" + slot)).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: /侧面.*更多操作/ }));
  expect(await screen.findByRole("menuitem", { name: "上传" })).toBeVisible();
});

it("造型补图只提交缺少的角度，保留已选的特写", async () => {
  vi.spyOn(API, "previewAssetViews").mockResolvedValue({
    calls: 1, prompts: ["pack"], estimated_cost: { USD: 0.28 }, slots: ["side", "back"], unpriced_count: 0,
  });
  const generate = vi.spyOn(API, "generateAssetViews").mockResolvedValue({ task_id: "view-1", deduped: false });
  vi.spyOn(useTasksStore.getState(), "refreshTasks").mockResolvedValue(undefined);
  render(<AssetViewsStrip {...owner} busy={false} hasPrimary
    statuses={{ closeup: { status: "stale", path: "characters/views/A/base/closeup.png" } }} />);
  const card = within(screen.getByTestId("asset-view-slot-closeup"));
  expect(card.getByText("已过期")).toBeVisible();
  await userEvent.click(card.getByRole("img"));
  expect(await screen.findByRole("dialog")).toBeVisible();
  await userEvent.keyboard("{Escape}");
  expect(await screen.findByText(/0\.28/)).toBeVisible();
  await userEvent.click(screen.getByTestId("asset-views-generate-pack"));
  expect(generate).toHaveBeenCalledWith(owner, ["side", "back"], undefined);
});

it("视图接口保留造型坐标并逐段编码版本路径", async () => {
  const request = vi.spyOn(apiTransport, "request").mockResolvedValue({});
  await API.previewAssetViews(owner, ["back"], undefined, "back");
  expect(request).toHaveBeenLastCalledWith("/projects/Demo/characters/A%20%26%20B/views/preview?derivative=closeup&slot=back", expect.anything());
  await API.getVersions("Demo", "character_views", "A & B/look-closeup/back");
  expect(request).toHaveBeenLastCalledWith("/projects/Demo/versions/character_views/A%20%26%20B/look-closeup/back", expect.anything());
});
