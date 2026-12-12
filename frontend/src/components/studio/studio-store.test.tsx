import { act, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useStudioScrollMemory, useStudioStore } from "./studio-store";

function ShotList() {
  const ref = useStudioScrollMemory<HTMLDivElement>("shots.list");
  return <div ref={ref} data-testid="list" />;
}

// jsdom 不做布局，元素也没有 scrollTo；这里补上滚动接口，只记录调用。
const originalScrollTo = HTMLElement.prototype.scrollTo;
const scrollTo = vi.fn();
beforeEach(() => {
  scrollTo.mockClear();
  HTMLElement.prototype.scrollTo = scrollTo as unknown as typeof HTMLElement.prototype.scrollTo;
});
afterEach(() => {
  HTMLElement.prototype.scrollTo = originalScrollTo;
});

function scrolledTo(element: HTMLElement, top: number) {
  Object.defineProperty(element, "scrollTop", { configurable: true, value: top });
}

describe("返回原处恢复滚动位置", () => {
  it("定位离开后列表卸载，返回时重新挂载的列表回到原位置", () => {
    useStudioStore.getState().enterProject("demo");
    const origin = render(<ShotList />);
    scrolledTo(origin.getByTestId("list"), 640);
    act(() => useStudioStore.getState().pushReturnPoint("/app/studio/demo/episodes/1/shots"));
    origin.unmount();

    act(() => {
      useStudioStore.getState().popReturnPoint();
    });
    render(<ShotList />);

    expect(scrollTo).toHaveBeenCalledExactlyOnceWith({ top: 640, left: 0 });
    expect(useStudioStore.getState().pendingScroll).toEqual({});
  });

  it("定位后列表仍在原处时，返回也恢复滚动位置", () => {
    useStudioStore.getState().enterProject("demo");
    const view = render(<ShotList />);
    const list = view.getByTestId("list");
    scrolledTo(list, 320);
    act(() => useStudioStore.getState().pushReturnPoint("/app/studio/demo/episodes/1/shots"));
    scrolledTo(list, 0);

    act(() => {
      useStudioStore.getState().popReturnPoint();
    });

    expect(scrollTo).toHaveBeenCalledExactlyOnceWith({ top: 320, left: 0 });
  });
});
