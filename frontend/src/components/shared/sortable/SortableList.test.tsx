import { useState } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "@/i18n";
import { SortableHandle, SortableItem, SortableList, useSortableMove, type SortableMove } from "./SortableList";

const ROW_HEIGHT = 40;

function Row({ id }: { id: string }) {
  const { canMoveBy, moveBy } = useSortableMove(id);
  return (
    <SortableItem id={id}>
      <SortableHandle label={`调整「${id}」的顺序`} />
      {id}
      <button type="button" disabled={!canMoveBy(-1)} onClick={() => moveBy(-1)}>
        上移 {id}
      </button>
      <button type="button" disabled={!canMoveBy(1)} onClick={() => moveBy(1)}>
        下移 {id}
      </button>
    </SortableItem>
  );
}

function Harness({
  onMove,
  canMove,
  disabled,
  onActiveChange,
}: {
  onMove?: (move: SortableMove<string>) => void;
  canMove?: (move: SortableMove<string>) => boolean;
  disabled?: boolean;
  onActiveChange?: (id: string | null) => void;
}) {
  const [ids, setIds] = useState(["甲", "乙", "丙"]);
  return (
    <SortableList
      ids={ids}
      getName={(id) => id}
      canMove={canMove}
      disabled={disabled}
      onActiveChange={onActiveChange}
      onMove={(move) => {
        onMove?.(move);
        setIds(move.ids);
      }}
    >
      <ul>
        {ids.map((id) => (
          <Row key={id} id={id} />
        ))}
      </ul>
    </SortableList>
  );
}

const order = () => screen.getAllByRole("listitem").map((item) => item.textContent?.match(/^(.)/)?.[1]);

describe("SortableList", () => {
  beforeEach(() => {
    // jsdom 不做布局：按条目在列表里的位置给出纵向排开的矩形，键盘拖动才有落点可算。
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
      const item = this.closest("li");
      const index = item ? Array.from(item.parentElement?.children ?? []).indexOf(item) : 0;
      return DOMRect.fromRect({ x: 0, y: index * ROW_HEIGHT, width: 300, height: ROW_HEIGHT });
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("lets a quick swipe scroll but reserves movement after a long press for sorting", () => {
    vi.useFakeTimers();
    render(<Harness />);
    const handle = screen.getByRole("button", { name: "调整「甲」的顺序" });
    const touch = (clientY: number) => ({ touches: [{ clientX: 10, clientY }], cancelable: true });

    fireEvent.touchStart(handle, touch(10));
    expect(fireEvent.touchMove(handle, touch(25))).toBe(true);
    act(() => { vi.advanceTimersByTime(220); });
    expect(fireEvent.touchMove(handle, touch(50))).toBe(true);
    fireEvent.touchEnd(handle);

    fireEvent.touchStart(handle, touch(10));
    act(() => { vi.advanceTimersByTime(220); });
    expect(fireEvent.touchMove(handle, touch(50))).toBe(false);
    fireEvent.touchCancel(handle);
  });

  it("keeps immediate direction and drop keys until pickup measurement is ready", async () => {
    const onMove = vi.fn();
    render(<Harness onMove={onMove} />);
    const handle = screen.getByRole("button", { name: "调整「甲」的顺序" });
    handle.focus();
    fireEvent.keyDown(handle, { code: "Space", key: " " });
    fireEvent.keyDown(handle, { code: "ArrowDown", key: "ArrowDown" });
    fireEvent.keyDown(handle, { code: "ArrowDown", key: "ArrowDown" });
    fireEvent.keyDown(handle, { code: "Space", key: " " });
    await waitFor(() => expect(order()).toEqual(["乙", "丙", "甲"]));
    expect(onMove).toHaveBeenCalledWith({ id: "甲", from: 0, to: 2, ids: ["乙", "丙", "甲"] });
  });

  it("puts the item back when the keyboard drag is cancelled", async () => {
    const onMove = vi.fn();
    render(<Harness onMove={onMove} />);

    screen.getByRole("button", { name: "调整「甲」的顺序" }).focus();
    await userEvent.keyboard(" ");
    await userEvent.keyboard("{ArrowDown}");
    await userEvent.keyboard("{Escape}");

    await waitFor(() => expect(screen.getByText(/已取消移动，「甲」回到第 1 项/)).toBeInTheDocument());
    expect(onMove).not.toHaveBeenCalled();
    expect(order()).toEqual(["甲", "乙", "丙"]);
  });

  it("refuses moves rejected by canMove, also when dropped with the keyboard", async () => {
    const onMove = vi.fn();
    render(<Harness onMove={onMove} canMove={(move) => move.id !== "甲" && move.to !== 0} />);
    expect(screen.getByRole("button", { name: "上移 乙" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "下移 甲" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "下移 乙" })).toBeEnabled();

    screen.getByRole("button", { name: "调整「乙」的顺序" }).focus();
    await userEvent.keyboard(" ");
    await userEvent.keyboard("{ArrowUp}");
    await userEvent.keyboard(" ");

    await waitFor(() => expect(screen.getByText(/「乙」不能移到这里，已回到第 2 项/)).toBeInTheDocument());
    expect(onMove).not.toHaveBeenCalled();
    expect(order()).toEqual(["甲", "乙", "丙"]);
  });

  it("renders plain items and disabled handles without DnD overhead when disabled", () => {
    const onMove = vi.fn();
    render(<Harness disabled onMove={onMove} />);
    expect(order()).toEqual(["甲", "乙", "丙"]);
    expect(screen.getByRole("button", { name: "调整「甲」的顺序" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "下移 甲" })).toBeDisabled();
    expect(onMove).not.toHaveBeenCalled();
  });

  it("restores keyboard drag reordering and active drag notifications after toggling disabled false -> true -> false", async () => {
    const onMove = vi.fn();
    const onActiveChange = vi.fn();
    const { rerender } = render(<Harness disabled={false} onMove={onMove} onActiveChange={onActiveChange} />);

    rerender(<Harness disabled={true} onMove={onMove} onActiveChange={onActiveChange} />);
    expect(screen.getByRole("button", { name: "调整「甲」的顺序" })).toBeDisabled();

    rerender(<Harness disabled={false} onMove={onMove} onActiveChange={onActiveChange} />);
    const handle = screen.getByRole("button", { name: "调整「甲」的顺序" });
    expect(handle).toBeEnabled();
    handle.focus();
    fireEvent.keyDown(handle, { code: "Space", key: " " });
    fireEvent.keyDown(handle, { code: "ArrowDown", key: "ArrowDown" });
    fireEvent.keyDown(handle, { code: "Space", key: " " });

    await waitFor(() => expect(order()).toEqual(["乙", "甲", "丙"]));
    expect(onMove).toHaveBeenCalledWith({ id: "甲", from: 0, to: 1, ids: ["乙", "甲", "丙"] });
    expect(onActiveChange).toHaveBeenCalledWith("甲");
    expect(onActiveChange).toHaveBeenLastCalledWith(null);
  });
});
