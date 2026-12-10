import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { API } from "@/api";
import { useAppStore } from "@/stores/app-store";
import type { WorkflowAdmission } from "@/types";
import { StoryboardBatchDialog } from "./StoryboardBatchDialog";

const BLOCKED: WorkflowAdmission = {
  decision: "blocked",
  operation: "generate_videos",
  selection: "missing_only",
  units: [
    {
      unit_id: "E1S02",
      admitted: false,
      problems: [{ code: "reference_asset_missing", message: "角色「Alice」还没有资产图" }],
    },
    { unit_id: "E1S01", admitted: true, withheld: true, problems: [] },
  ],
};

beforeEach(() => {
  useAppStore.setState(useAppStore.getInitialState(), true);
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("StoryboardBatchDialog", () => {

  it("shows the priced total and how many items are unpriced", async () => {
    vi.spyOn(API, "previewStoryboardBatch").mockResolvedValue({
      targets: [{ unit_id: "E1S01" }, { unit_id: "E1S02" }, { unit_id: "E1S03" }],
      skipped: [],
      estimated_cost: { USD: 0.13 },
      unpriced_count: 2,
    });

    render(<StoryboardBatchDialog projectName="demo" episode={1} kind="videos" onClose={vi.fn()} />);

    expect(await screen.findByText("预估费用：$0.13")).toBeInTheDocument();
    expect(screen.getByText("另有 2 项未定价，未计入预估费用")).toBeInTheDocument();
  });

  it("keeps the dialog open with the reasons when the video batch is refused on submit", async () => {
    vi.spyOn(API, "previewStoryboardBatch").mockResolvedValue({
      targets: [{ unit_id: "E1S01" }, { unit_id: "E1S02" }],
      skipped: [],
      estimated_cost: { USD: 1.2 },
      unpriced_count: 0,
      admission: { ...BLOCKED, decision: "admitted", units: [] },
    });
    vi.spyOn(API, "submitStoryboardBatch").mockResolvedValue({
      batch_id: null,
      task_ids_by_unit: {},
      skipped: [],
      enqueue_failures: [],
      admission: BLOCKED,
    });
    const onClose = vi.fn();

    render(<StoryboardBatchDialog projectName="demo" episode={1} kind="videos" onClose={onClose} />);
    await screen.findByText("预估费用：$1.20");
    fireEvent.click(screen.getByRole("button", { name: "开始生成" }));

    expect(await screen.findByText("角色「Alice」还没有资产图")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "开始生成" })).toBeDisabled();
    expect(onClose).not.toHaveBeenCalled();
    expect(useAppStore.getState().toast).toBeNull();
  });
});
