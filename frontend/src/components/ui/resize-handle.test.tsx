import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { ResizeHandle } from "./resize-handle";

it("左边缘向左增宽，捕获拖动并限制范围，双击重置", () => {
  const resize = vi.fn();
  render(<ResizeHandle label="检查器" width={340} min={320} max={480} edge="left" onResize={resize} />);
  const handle = screen.getByRole("separator");
  handle.setPointerCapture = vi.fn();
  fireEvent.keyDown(handle, { key: "ArrowLeft" });
  expect(resize).toHaveBeenLastCalledWith(356);
  fireEvent.pointerDown(handle, { pointerId: 1, button: 0, clientX: 400 });
  expect(handle.setPointerCapture).toHaveBeenCalledWith(1);
  fireEvent.pointerMove(handle, { pointerId: 1, clientX: 50 });
  expect(resize).toHaveBeenLastCalledWith(480);
  fireEvent.pointerMove(handle, { pointerId: 1, clientX: 500 });
  expect(resize).toHaveBeenLastCalledWith(320);
  fireEvent.pointerUp(handle, { pointerId: 1 });
  fireEvent.pointerMove(handle, { pointerId: 1, clientX: 402 });
  expect(resize).toHaveBeenCalledTimes(3);
  fireEvent.doubleClick(handle);
  expect(resize).toHaveBeenLastCalledWith(null);
});
