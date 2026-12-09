import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ShotList } from "./ShotList";
import type { NarrationSegment } from "@/types";
import { makeNarrationSegment } from "@/test/factories";

function renderList(
  segments: NarrationSegment[],
  overrides: { onMove?: (itemId: string, afterId: string | null) => void; selectedIndex?: number } = {},
) {
  return render(
    <ShotList
      segments={segments}
      selectedIndex={overrides.selectedIndex ?? 0}
      onSelect={vi.fn()}
      contentMode="narration"
      projectName="demo"
      collapsed={false}
      onToggleCollapse={vi.fn()}
      onMove={overrides.onMove}
    />,
  );
}

describe("ShotList 稳定 ID 展示与搜索", () => {
  it("独占一行显示带 translate=no 的完整稳定 ID，状态徽标与时长同处元数据行且不显示缩略图位置角标", () => {
    renderList([
      makeNarrationSegment({
        segment_id: "E1S01_split_1",
        novel_text: "雨夜旧城的街景",
        duration_seconds: 8,
        generated_assets: {
          storyboard_image: "storyboards/e1s01.png",
          storyboard_last_image: null,
          grid_id: null,
          grid_cell_index: null,
          video_clip: null,
          video_thumbnail: null,
          video_uri: null,
          status: "storyboard_ready",
        },
      }),
      makeNarrationSegment({
        segment_id: "E1S02",
        novel_text: "清晨码头薄雾",
        duration_seconds: 4,
      }),
    ]);

    const firstId = screen.getByText("E1S01_split_1");
    expect(firstId).toHaveAttribute("translate", "no");
    expect(screen.getByText("E1S02")).toHaveAttribute("translate", "no");
    expect(screen.queryByRole("img", { name: /^分镜 \d+$/ })).not.toBeInTheDocument();

    const firstButton = firstId.closest("button");
    expect(firstButton).not.toBeNull();
    const statusBadge = within(firstButton!).getByText(/分镜就绪|Storyboard ready/);
    const duration = within(firstButton!).getByText(/^(8 ?秒|8s)$/);
    expect(statusBadge.parentElement).toBe(duration.parentElement);
    expect(statusBadge.parentElement).not.toBe(firstId.parentElement);
  });

  it("调整顺序后稳定 ID 保持不变，纯数字搜索跟随新位置", () => {
    const first = makeNarrationSegment({ segment_id: "E1S01", novel_text: "第一幕街道" });
    const second = makeNarrationSegment({ segment_id: "E1S02", novel_text: "第二幕茶馆" });
    const { rerender } = renderList([first, second]);

    rerender(
      <ShotList
        segments={[second, first]}
        selectedIndex={0}
        onSelect={vi.fn()}
        contentMode="narration"
        projectName="demo"
        collapsed={false}
        onToggleCollapse={vi.fn()}
      />,
    );

    const items = screen.getAllByRole("listitem");
    expect(within(items[0]).getByText("E1S02")).toBeInTheDocument();
    expect(within(items[1]).getByText("E1S01")).toBeInTheDocument();

    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "1" } });
    expect(screen.getByText("E1S02")).toBeInTheDocument();
    expect(screen.queryByText("E1S01")).not.toBeInTheDocument();
  });

  it("支持按完整 ID、正文与纯数字位置搜索，纯数字不误命中其他分镜 ID，空白输入恢复完整列表并保持可排序", () => {
    const segments = [
      makeNarrationSegment({ segment_id: "E1S01", novel_text: "夜色压低城墙" }),
      makeNarrationSegment({ segment_id: "E1S02", novel_text: "茶馆木窗微开" }),
      makeNarrationSegment({ segment_id: "E1S12", novel_text: "巷口灯火微弱" }),
    ];
    renderList(segments, { onMove: vi.fn() });
    const searchbox = screen.getByRole("searchbox");

    fireEvent.change(searchbox, { target: { value: "  e1s12  " } });
    expect(screen.getByText("E1S12")).toBeInTheDocument();
    expect(screen.queryByText("E1S01")).not.toBeInTheDocument();
    expect(screen.queryByText("E1S02")).not.toBeInTheDocument();

    fireEvent.change(searchbox, { target: { value: "2" } });
    expect(screen.getByText("E1S02")).toBeInTheDocument();
    expect(screen.queryByText("E1S01")).not.toBeInTheDocument();
    expect(screen.queryByText("E1S12")).not.toBeInTheDocument();

    fireEvent.change(searchbox, { target: { value: "1" } });
    expect(screen.getByText("E1S01")).toBeInTheDocument();
    expect(screen.queryByText("E1S02")).not.toBeInTheDocument();
    expect(screen.queryByText("E1S12")).not.toBeInTheDocument();

    fireEvent.change(searchbox, { target: { value: " 茶馆 " } });
    expect(screen.getByText("E1S02")).toBeInTheDocument();
    expect(screen.queryByText("E1S01")).not.toBeInTheDocument();

    fireEvent.change(searchbox, { target: { value: "   " } });
    expect(screen.getAllByRole("listitem")).toHaveLength(3);
    expect(screen.getByRole("button", { name: "调整「分镜 1」的顺序" })).toBeEnabled();
  });

  it("展开与收起态都在章节切分点分镜处显示边界标记", () => {
    const segments = [
      makeNarrationSegment({ segment_id: "E1S01", segment_break: false }),
      makeNarrationSegment({ segment_id: "E1S02", segment_break: true }),
    ];
    const { rerender } = renderList(segments);
    const items = screen.getAllByRole("listitem");
    expect(within(items[0]).queryByText("章节切分点")).not.toBeInTheDocument();
    expect(within(items[1]).getByText("章节切分点")).toBeInTheDocument();

    rerender(
      <ShotList
        segments={segments}
        selectedIndex={0}
        onSelect={vi.fn()}
        contentMode="narration"
        projectName="demo"
        collapsed
        onToggleCollapse={vi.fn()}
      />,
    );
    expect(screen.getByRole("button", { name: "分镜 2 · 章节切分点" })).toBeInTheDocument();
  });

  it("仅在 pending_authoring 为真时标「待编写」，历史空提示词条目不误标", () => {
    renderList([
      makeNarrationSegment({ segment_id: "E1S01", image_prompt: null, video_prompt: null }),
      makeNarrationSegment({ segment_id: "E1S02", pending_authoring: true }),
      makeNarrationSegment({ segment_id: "E1S03", pending_authoring: false }),
    ]);
    const items = screen.getAllByRole("listitem");
    expect(within(items[0]).queryByText("待编写")).not.toBeInTheDocument();
    expect(within(items[1]).getByText("待编写")).toBeInTheDocument();
    expect(within(items[2]).queryByText("待编写")).not.toBeInTheDocument();
  });
});
