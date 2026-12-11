import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { API } from "@/api";
import { useAppStore } from "@/stores/app-store";
import { useAssetSheetBatchStore } from "@/stores/asset-sheet-batch-store";
import { AssetSheetBatchDialog } from "./AssetSheetBatchDialog";

beforeEach(() => {
  useAppStore.setState(useAppStore.getInitialState(), true);
  useAssetSheetBatchStore.setState(useAssetSheetBatchStore.getInitialState(), true);
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("AssetSheetBatchDialog", () => {

  it("shows the priced total and how many sheets are unpriced", async () => {
    vi.spyOn(API, "previewAssetSheetBatch").mockResolvedValue({
      targets: [
        { unit_id: "prop/玉佩", asset_type: "prop", name: "玉佩", derivative: null, depends_on: null },
        { unit_id: "prop/折扇", asset_type: "prop", name: "折扇", derivative: null, depends_on: null },
      ],
      skipped: [],
      estimated_cost: { USD: 0.06 },
      unpriced_count: 1,
    });

    render(<AssetSheetBatchDialog projectName="demo" scope={{ asset_type: "prop" }} onClose={vi.fn()} />);

    expect(await screen.findByText("预估费用：$0.06")).toBeInTheDocument();
    expect(screen.getByText("另有 1 项未定价，未计入预估费用")).toBeInTheDocument();
  });

  it("tracks an entirely unqueued failed batch without a success toast", async () => {
    vi.spyOn(API, "previewAssetSheetBatch").mockResolvedValue({
      targets: [{ unit_id: "prop/玉佩", asset_type: "prop", name: "玉佩", derivative: null, depends_on: null }],
      skipped: [],
      estimated_cost: null,
      unpriced_count: 0,
    });
    vi.spyOn(API, "submitAssetSheetBatch").mockResolvedValue({
      batch_id: "failed-batch",
      members: [{ unit_id: "prop/玉佩", asset_type: "prop", name: "玉佩", derivative: null, task_id: null, deduped: false, status: "failed" }],
    });
    render(<AssetSheetBatchDialog projectName="demo" scope={{ asset_type: "prop" }} onClose={vi.fn()} />);
    await screen.findByText("将生成 1 张");
    fireEvent.click(screen.getByRole("button", { name: "开始生成" }));

    await waitFor(() => expect(useAssetSheetBatchStore.getState().batches["failed-batch"]?.members).toHaveLength(1));
    expect(useAppStore.getState().toast).toBeNull();
  });
});
