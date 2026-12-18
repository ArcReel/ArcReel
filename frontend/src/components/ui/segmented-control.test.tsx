import { fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { expect, it } from "vitest";
import { SegmentedControl } from "./segmented-control";

it("滑块跟随选中项，方向键环绕并移动焦点", () => {
  function Example() {
    const [value, set] = useState("a");
    return <SegmentedControl label="视图" options={[{value:"a", label:"列表"}, {value:"b", label:"网格", meta: 6}]}
      value={value} onChange={set} variant="square" />;
  }
  const { container } = render(<Example />);
  const [list, grid] = screen.getAllByRole("button");
  screen.getByRole("group").getBoundingClientRect = () => new DOMRect(9.25, 0, 140, 32);
  grid.getBoundingClientRect = () => new DOMRect(64.75, 0, 78.25, 32);
  fireEvent.keyDown(list, { key: "ArrowLeft" });
  expect(grid).toHaveFocus();
  expect(grid).toHaveAttribute("aria-pressed", "true");
  expect(container.querySelector(".sg-seg-thumb")).toHaveStyle({ width: "78.25px", transform: "translateX(55.5px)" });
  fireEvent.keyDown(grid, { key: "ArrowRight" });
  expect(list).toHaveFocus();
  fireEvent.click(grid);
  expect(grid).toHaveTextContent("网格6");
});
