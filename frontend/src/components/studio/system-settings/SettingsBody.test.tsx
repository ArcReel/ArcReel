import { render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { SettingsBody } from "./SettingsBody";

afterEach(() => { vi.unstubAllGlobals(); });

it.each([
  { position: "上方控件仍可见", scrollTop: 50, controlBottom: 40, expected: 50 },
  { position: "滚动接近底部", scrollTop: 480, controlBottom: 400, expected: 544 },
  { position: "焦点控件被遮挡", scrollTop: 100, controlBottom: 560, expected: 180 },
])("保存栏出现时按控件位置调整滚动：$position", ({ scrollTop, controlBottom, expected }) => {
  let resize!: () => void;
  vi.stubGlobal("ResizeObserver", class extends ResizeObserver {
    constructor(callback: ResizeObserverCallback) {
      super(callback);
      resize = () => callback([], this);
    }
  });

  render(<SettingsBody tier="constrained"><input type="checkbox" /></SettingsBody>);
  const main = screen.getByRole("main");
  const control = screen.getByRole("checkbox");
  const footer = main.nextElementSibling as HTMLElement;
  control.focus();
  main.scrollTop = scrollTop;
  // 保存栏占据 64px 后，正文可视高度从 560px 缩到 496px。
  Object.defineProperties(main, { scrollHeight: { value: 1060 }, clientHeight: { value: 496 } });
  vi.spyOn(main, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 320, 496));
  vi.spyOn(control, "getBoundingClientRect").mockReturnValue(new DOMRect(0, controlBottom - 20, 20, 20));
  footer.style.margin = "8px";
  Object.defineProperty(footer, "offsetHeight", { value: 48 });
  resize();

  expect(main.scrollTop).toBe(expected);
});
