import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { API } from "@/api";
import { useProjectsStore } from "@/stores/projects-store";
import { createDeferred } from "@/test/deferred";
import { makeTask } from "@/test/factories";
import { seedTasks } from "@/test/task-state";
import { EpisodeSheets } from "./EpisodeSheets";
import { SheetDecisionActions } from "./sheet-generation";

afterEach(() => vi.restoreAllMocks());

const sheet = (token: string, dirty = false) => <SheetDecisionActions project="demo" dirty={dirty} disabled={false} row={{
  asset_type: "character", unit_id: "character/林夕", name: "林夕", derivative: null,
  status: "stale", description_missing: false, image_to_image: false,
  previous_text: "白衣", current_text: "黑衣", reasons: ["description_changed", "style_changed"],
  snapshot: `versions/${token}.png`, keep_token: token,
}}>
  {(writing) => <button disabled={writing}>重新生成设定图</button>}
</SheetDecisionActions>;

it("shows changes on demand and keeps the selected sheet in one click", () => {
  const keep = vi.spyOn(API, "keepAssetSheet").mockReturnValue(createDeferred<{ unit_id: string }>().promise);
  const view = render(sheet("first", true));
  expect(screen.getByRole("button", { name: "沿用旧图" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "查看改动" }));
  const dialog = within(screen.getByRole("dialog"));
  expect(dialog.getByRole("button", { name: "沿用旧图" })).toBeDisabled();
  expect(dialog.getByRole("button", { name: "沿用旧图" })).toHaveAttribute("title", expect.stringContaining("保存"));
  expect(dialog.getByText("白衣")).toBeVisible();
  expect(dialog.getByText("黑衣")).toBeVisible();
  expect(dialog.getByRole("img")).toHaveAttribute("src", expect.stringContaining("versions/first.png"));
  expect(keep).not.toHaveBeenCalled();
  view.rerender(sheet("second"));
  const button = screen.getByRole("button", { name: "沿用旧图" });
  fireEvent.click(button);
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(button).toBeDisabled();
  expect(screen.getByRole("button", { name: "重新生成设定图" })).toBeDisabled();
  expect(keep).toHaveBeenCalledExactlyOnceWith("demo", "character/林夕", "second");
});

it.each(["busy", "network"])("allows retrying in the sheet comparison after a %s error", async (reason) => {
  vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");
  const keep = vi.spyOn(API, "keepAssetSheet").mockResolvedValue({ unit_id: "character/林夕" });
  if (reason === "network") keep.mockRejectedValueOnce(new Error("Network error"));
  render(sheet("seen"));
  fireEvent.click(screen.getByRole("button", { name: "查看改动" }));
  const dialog = within(screen.getByRole("dialog"));
  const button = dialog.getByRole("button", { name: "沿用旧图" });
  if (reason === "busy") {
    seedTasks([makeTask({ project_name: "demo", task_type: "character", resource_id: "林夕", status: "running" })]);
  }
  fireEvent.click(button);
  seedTasks([]);
  await waitFor(() => expect(button).toBeEnabled());
  expect(screen.getByRole("dialog")).toBeVisible();
  fireEvent.click(button);
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  expect(keep).toHaveBeenCalledTimes(reason === "busy" ? 1 : 2);
  expect(keep).toHaveBeenLastCalledWith("demo", "character/林夕", "seen");
});

it("only quotes the selected sheets, multiplying unit prices by the number of candidates", async () => {
  const submit = vi.spyOn(API, "submitGeneration").mockResolvedValue({ generation_batch: {
    batch_id: "batch", project: "demo", done: false, skipped: [], members: [],
  } });
  render(<EpisodeSheets project="demo" episode={null} label="demo" onClose={vi.fn()} estimate={{
    targets: ["character/Alice", "scene/Park"].map(unit_id => ({ unit_id, estimated_cost: { USD: 2 } })),
    skipped: [], estimated_cost: { USD: 4 }, unpriced_count: 0,
  }} />);
  fireEvent.change(screen.getByLabelText("每项数量"), { target: { value: "3" } });
  expect(screen.getByText("生成项").closest("dl")).toHaveTextContent(/生成项2每项数量3预计调用6估算费用.*12/);
  fireEvent.click(screen.getByRole("checkbox", { name: "Park" }));
  expect(screen.getByText("生成项").closest("dl")).toHaveTextContent(/生成项1每项数量3预计调用3估算费用.*6/);
  fireEvent.click(screen.getByRole("button", { name: /生成 1 张/ }));
  expect(submit).toHaveBeenCalledWith("demo", expect.objectContaining({ unit_ids: ["character/Alice"], count: 3 }));
  expect(await screen.findByRole("button", { name: "关闭" })).toBeVisible();
});
