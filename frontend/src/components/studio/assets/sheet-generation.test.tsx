import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { API } from "@/api";
import { createDeferred } from "@/test/deferred";
import { EpisodeSheets } from "./EpisodeSheets";
import { KeepSheet } from "./sheet-generation";

afterEach(() => vi.restoreAllMocks());

it("预览失败后须重新加载，换版不能沿用上次预览的确认状态", () => {
  const keep = vi.spyOn(API, "keepAssetSheet").mockReturnValue(createDeferred<{ unit_id: string }>().promise);
  const sheet = (token: string) => <KeepSheet project="demo" disabled={false} row={{
    asset_type: "character", unit_id: "character/林夕", name: "林夕", derivative: null,
    status: "stale", description_missing: false, image_to_image: false,
    description: "白衣", snapshot: `versions/${token}.png`, keep_token: token,
  }} />;
  const view = render(sheet("first"));
  const open = () => fireEvent.click(screen.getByRole("button", { name: "沿用旧图" }));
  open();
  const confirm = () => within(screen.getByRole("dialog")).getByRole("button", { name: "沿用旧图" });
  const broken = screen.getByRole("img");
  fireEvent.error(broken);
  expect(screen.getByRole("alert")).toHaveTextContent("预览");
  expect(confirm()).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "重新加载" }));
  fireEvent.load(broken);
  expect(confirm()).toBeDisabled();
  fireEvent.load(screen.getByRole("img"));
  expect(confirm()).toBeEnabled();
  view.rerender(sheet("second"));
  open();
  fireEvent.click(confirm());
  expect(keep).not.toHaveBeenCalled();
  expect(screen.getByRole("img")).toHaveAttribute("src", expect.stringContaining("versions/second.png"));
  fireEvent.load(screen.getByRole("img"));
  fireEvent.click(confirm());
  expect(keep).toHaveBeenCalledWith("demo", "character/林夕", "second");
});

it("only quotes the selected sheets, multiplying unit prices by the number of candidates", async () => {
  const submit = vi.spyOn(API, "submitGeneration").mockResolvedValue({ generation_batch: {
    batch_id: "batch", project: "demo", done: false, skipped: [], members: [],
  } });
  render(<EpisodeSheets project="demo" episode={null} label="demo" onClose={vi.fn()} estimate={{
    targets: ["character/Alice", "scene/Park"].map(unit_id => ({ unit_id, estimated_cost: { USD: 2 } })),
    skipped: [], estimated_cost: { USD: 4 }, unpriced_count: 0,
  }} />);
  fireEvent.change(screen.getByLabelText("每目标候选数"), { target: { value: "3" } });
  expect(screen.getByText("目标数").closest("dl")).toHaveTextContent(/目标数2每目标候选数3预计调用数6估算费用.*12/);
  fireEvent.click(screen.getByRole("checkbox", { name: "Park" }));
  expect(screen.getByText("目标数").closest("dl")).toHaveTextContent(/目标数1每目标候选数3预计调用数3估算费用.*6/);
  fireEvent.click(screen.getByRole("button", { name: /生成 1 张/ }));
  expect(submit).toHaveBeenCalledWith("demo", expect.objectContaining({ unit_ids: ["character/Alice"], count: 3 }));
  expect(await screen.findByRole("button", { name: "关闭" })).toBeVisible();
});
