import { afterEach, describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { UnitList } from "./UnitList";
import type { ReferenceVideoUnit } from "@/types";

function mkUnit(id: string, overrides: Partial<ReferenceVideoUnit> = {}): ReferenceVideoUnit {
  return {
    unit_id: id,
    text: "@[张三] enter the pub",
    duration_seconds: 3,
    note: null,
    generated_assets: {
      storyboard_image: null,
      storyboard_last_image: null,
      grid_id: null,
      grid_cell_index: null,
      video_clip: null,
      video_uri: null,
      status: "pending",
      video_generated_at: null,
    },
    ...overrides,
  };
}

describe("UnitList", () => {
  it("renders empty state when no units", () => {
    render(<UnitList units={[]} selectedId={null} onSelect={vi.fn()} onAdd={vi.fn()} />);
    expect(screen.getByText(/No video units in this episode yet|本集还没有视频单元/)).toBeInTheDocument();
  });

  it("renders a row per unit with its stable ID on a dedicated line, prompt preview, and status with duration in the metadata row", () => {
    render(
      <UnitList
        units={[mkUnit("E1U4"), mkUnit("E1U9_split_1", { duration_seconds: 8 })]}
        selectedId={null}
        onSelect={vi.fn()}
        onAdd={vi.fn()}
      />,
    );
    const firstRow = screen.getByTestId("unit-row-E1U4");
    const secondRow = screen.getByTestId("unit-row-E1U9_split_1");
    const firstId = within(firstRow).getByText("E1U4");
    const secondId = within(secondRow).getByText("E1U9_split_1");
    expect(firstId).toHaveAttribute("translate", "no");
    expect(secondId).toHaveAttribute("translate", "no");
    expect(screen.queryByRole("img", { name: /^视频单元 \d+$/ })).not.toBeInTheDocument();
    expect(screen.getAllByText(/enter the pub/)).toHaveLength(2);
    const firstDuration = within(firstRow).getByText(/^(3s|3 ?秒)$/);
    const firstStatus = within(firstRow).getByText(/未生成|Pending/);
    expect(firstStatus.parentElement).toBe(firstDuration.parentElement);
    expect(firstStatus.parentElement).not.toBe(firstId.parentElement);
    expect(within(secondRow).getByText(/^(8s|8 ?秒)$/)).toBeInTheDocument();
  });

  it("keeps stable IDs unchanged after reordering and updates positional search", () => {
    const first = mkUnit("E1U4", { text: "第一段镜头" });
    const second = mkUnit("E1U9", { text: "第二段镜头" });
    const { rerender } = render(
      <UnitList units={[first, second]} selectedId={null} onSelect={vi.fn()} onAdd={vi.fn()} />,
    );

    rerender(<UnitList units={[second, first]} selectedId={null} onSelect={vi.fn()} onAdd={vi.fn()} />);

    const items = screen.getAllByRole("listitem");
    expect(within(items[0]).getByText("E1U9")).toBeInTheDocument();
    expect(within(items[1]).getByText("E1U4")).toBeInTheDocument();

    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "1" } });
    expect(screen.getByTestId("unit-row-E1U9")).toBeInTheDocument();
    expect(screen.queryByTestId("unit-row-E1U4")).not.toBeInTheDocument();
  });

  it("filters by stable ID, exact position without false ID matches, and text; whitespace restores all units", () => {
    render(
      <UnitList
        units={[
          mkUnit("E1U1", { text: "茶馆二楼" }),
          mkUnit("E1U2", { text: "码头薄雾" }),
          mkUnit("E1U12", { text: "巷口灯火" }),
        ]}
        selectedId={null}
        onSelect={vi.fn()}
        onAdd={vi.fn()}
        onMove={vi.fn()}
      />,
    );
    const searchbox = screen.getByRole("searchbox");

    fireEvent.change(searchbox, { target: { value: "  e1u12  " } });
    expect(screen.getByTestId("unit-row-E1U12")).toBeInTheDocument();
    expect(screen.queryByTestId("unit-row-E1U1")).not.toBeInTheDocument();
    expect(screen.queryByTestId("unit-row-E1U2")).not.toBeInTheDocument();

    fireEvent.change(searchbox, { target: { value: "2" } });
    expect(screen.getByTestId("unit-row-E1U2")).toBeInTheDocument();
    expect(screen.queryByTestId("unit-row-E1U1")).not.toBeInTheDocument();
    expect(screen.queryByTestId("unit-row-E1U12")).not.toBeInTheDocument();

    fireEvent.change(searchbox, { target: { value: "1" } });
    expect(screen.getByTestId("unit-row-E1U1")).toBeInTheDocument();
    expect(screen.queryByTestId("unit-row-E1U2")).not.toBeInTheDocument();
    expect(screen.queryByTestId("unit-row-E1U12")).not.toBeInTheDocument();

    fireEvent.change(searchbox, { target: { value: "  码头 " } });
    expect(screen.getByTestId("unit-row-E1U2")).toBeInTheDocument();
    expect(screen.queryByTestId("unit-row-E1U1")).not.toBeInTheDocument();

    fireEvent.change(searchbox, { target: { value: "   " } });
    expect(screen.getAllByRole("listitem")).toHaveLength(3);
    expect(screen.getByRole("button", { name: "调整「视频单元 1」的顺序", description: /空格|space/i })).toBeEnabled();
  });

  it("highlights the selected unit", () => {
    render(
      <UnitList
        units={[mkUnit("E1U1"), mkUnit("E1U2")]}
        selectedId="E1U2"
        onSelect={vi.fn()}
        onAdd={vi.fn()}
      />,
    );
    expect(screen.getByTestId("unit-row-E1U2")).toHaveAttribute("aria-current", "true");
    expect(screen.getByTestId("unit-row-E1U1")).not.toHaveAttribute("aria-current");
  });

  it("calls onSelect when a row is clicked", () => {
    const onSelect = vi.fn();
    render(
      <UnitList units={[mkUnit("E1U1")]} selectedId={null} onSelect={onSelect} onAdd={vi.fn()} />,
    );
    fireEvent.click(screen.getByTestId("unit-row-E1U1"));
    expect(onSelect).toHaveBeenCalledWith("E1U1");
  });

  it("calls onAdd when the 'new unit' button is clicked", () => {
    const onAdd = vi.fn();
    render(<UnitList units={[]} selectedId={null} onSelect={vi.fn()} onAdd={onAdd} />);
    fireEvent.click(screen.getByRole("button", { name: /Add video unit|新增视频单元/ }));
    expect(onAdd).toHaveBeenCalled();
  });

  describe("排序", () => {
    afterEach(() => vi.restoreAllMocks());

    function layoutRows() {
      // jsdom 不做布局：按条目在列表里的位置给出纵向排开的矩形，键盘拖动才有落点可算。
      vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
        const item = this.closest("li");
        const index = item ? Array.from(item.parentElement?.children ?? []).indexOf(item) : 0;
        return DOMRect.fromRect({ x: 0, y: index * 60, width: 300, height: 60 });
      });
    }

    it("用键盘把单元后移一位，提交为移到下一个单元之后", async () => {
      layoutRows();
      const onMove = vi.fn().mockResolvedValue(undefined);
      const units = [mkUnit("E1U1"), mkUnit("E1U2"), mkUnit("E1U3")];
      render(<UnitList units={units} selectedId={null} onSelect={vi.fn()} onAdd={vi.fn()} onMove={onMove} />);

      screen.getByRole("button", { name: "调整「视频单元 1」的顺序", description: /空格|space/i }).focus();
      await userEvent.keyboard(" ");
      await waitFor(() => expect(screen.getByText(/已拿起|picked up/i)).toBeInTheDocument());
      await userEvent.keyboard("{ArrowDown}");
      await waitFor(() => expect(screen.getByText(/移到第 2 项|moved to position 2/i)).toBeInTheDocument());
      await userEvent.keyboard(" ");

      await waitFor(() => expect(onMove).toHaveBeenCalledWith("E1U1", "E1U2"));
    });

    it("按搜索词筛选时不能排序", () => {
      const units = [mkUnit("E1U1"), mkUnit("E1U2", { text: "另一段" })];
      render(<UnitList units={units} selectedId={null} onSelect={vi.fn()} onAdd={vi.fn()} onMove={vi.fn()} />);
      fireEvent.change(screen.getByRole("searchbox"), { target: { value: "pub" } });
      expect(screen.getByRole("button", { name: "调整「视频单元 1」的顺序", description: /空格|space/i })).toBeDisabled();
    });
  });
});
