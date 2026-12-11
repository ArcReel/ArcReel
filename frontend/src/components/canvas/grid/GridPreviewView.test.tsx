import { seedTaskState } from "@/test/task-state";
import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { API } from "@/api";
import type { NarrationSegment } from "@/types";
import { GridPreviewView } from "./GridPreviewView";

vi.mock("./GridPreviewPanel", () => ({
  GridPreviewPanel: () => <div data-testid="grid-panel" />,
}));

function makeSegments(count: number): NarrationSegment[] {
  return Array.from({ length: count }, (_, i) => ({
    segment_id: `SEG-${i + 1}`,
    episode: 1,
    duration_seconds: 5,
    segment_break: false,
    novel_text: "",
    characters_in_segment: [],
    image_prompt: "",
    video_prompt: "",
  })) as NarrationSegment[];
}

function renderView(segments: NarrationSegment[], onGenerateGrid?: () => Promise<void>) {
  return render(
    <GridPreviewView
      projectName="demo"
      episode={1}
      scriptFile="episode_1.json"
      segments={segments}
      contentMode="narration"
      onGenerateGrid={onGenerateGrid}
    />,
  );
}



beforeEach(() => {
  vi.spyOn(API, "listGrids").mockResolvedValue([]);
  seedTaskState({ tasks: [], optimisticMarks: new Map(), });
});

describe("GridPreviewView 的档位与批次预览", () => {

  it("切到另一集后不再显示上一集的超限原因，即使新一集的能力请求失败", async () => {
    const reason = "本次有 3 张参考图，超出 2 张上限的是花店";
    vi.spyOn(API, "getGridCapability")
      .mockResolvedValueOnce({
        large_grid_allowed: false, max_cell_count: 9,
        reference_inputs: [{ scene_ids: ["SEG-1"], count: 3, limit: 2, message: reason }],
      })
      .mockRejectedValue(new Error("boom"));
    const segments = makeSegments(2);
    const view = renderView(segments);
    expect(await screen.findByText(new RegExp(reason))).toBeInTheDocument();

    view.rerender(
      <GridPreviewView projectName="demo" episode={2} scriptFile="episode_2.json" segments={segments} contentMode="narration" />,
    );

    await waitFor(() => expect(screen.queryByText(new RegExp(reason))).not.toBeInTheDocument());
  });

  it("放行大宫格时按 5×5 切块，批次数取实际入队张数", async () => {
    vi.spyOn(API, "getGridCapability").mockResolvedValue({
      large_grid_allowed: true,
      max_cell_count: 25,
    });

    renderView(makeSegments(30));

    await waitFor(() => expect(screen.getByText(/^1 组 · 2 张联合图 · 30 格/)).toBeInTheDocument());
    expect(screen.getByText(/5×5/)).toBeInTheDocument();
  });

  it("门控生效时封顶 3×3，同一批场景切成更多张", async () => {
    vi.spyOn(API, "getGridCapability").mockResolvedValue({
      large_grid_allowed: false,
      max_cell_count: 9,
    });

    renderView(makeSegments(30));

    await waitFor(() => expect(screen.getByText(/^1 组 · 4 张联合图 · 30 格/)).toBeInTheDocument());
    expect(screen.getByText(/3×3/)).toBeInTheDocument();
  });
});
