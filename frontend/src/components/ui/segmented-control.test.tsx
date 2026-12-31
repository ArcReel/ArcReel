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
  Object.defineProperties(grid, { offsetLeft: { value: 56 }, offsetWidth: { value: 78 } });
  fireEvent.keyDown(list, { key: "ArrowLeft" });
  expect(grid).toHaveFocus();
  expect(grid).toHaveAttribute("aria-pressed", "true");
  expect(container.querySelector(".sg-seg-thumb")).toHaveStyle({ width: "78px", transform: "translateX(56px)" });
  fireEvent.keyDown(grid, { key: "ArrowRight" });
  expect(list).toHaveFocus();
  expect(grid).toHaveAttribute("aria-pressed", "false");
  fireEvent.click(grid);
  expect(grid).toHaveAttribute("aria-pressed", "true");
  expect(list).toHaveAttribute("aria-pressed", "false");
  expect(grid).toHaveTextContent("网格6");
});
