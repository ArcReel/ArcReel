import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { DEMO_PROJECT_NAME } from "@/onboarding/demo-project";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { StudioWorkbench } from "./StudioWorkbench";
import { useStudioScrollMemory, useStudioStore } from "./studio-store";

function ShotList() {
  const ref = useStudioScrollMemory<HTMLDivElement>("shots.list");
  return <div ref={ref} data-testid="list" />;
}

// jsdom 不做布局，补上 scrollTo 以验证实际恢复到哪个容器。
const originalScrollTo = HTMLElement.prototype.scrollTo;
const scrollTo = vi.fn(function (this: HTMLElement, { top, left }: ScrollToOptions) {
  this.scrollTop = top ?? 0;
  this.scrollLeft = left ?? 0;
});
beforeEach(() => {
  scrollTo.mockClear();
  HTMLElement.prototype.scrollTo = scrollTo as unknown as typeof HTMLElement.prototype.scrollTo;
});
afterEach(() => {
  HTMLElement.prototype.scrollTo = originalScrollTo;
});

describe("返回原处恢复滚动位置", () => {
  it("定位离开后列表卸载，返回时重新挂载的列表回到原位置", () => {
    useStudioStore.getState().enterProject("demo");
    const origin = render(<ShotList />);
    origin.getByTestId("list").scrollTop = 640;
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
    list.scrollTop = 320;
    act(() => useStudioStore.getState().pushReturnPoint("/app/studio/demo/episodes/1/shots"));
    list.scrollTop = 0;

    act(() => {
      useStudioStore.getState().popReturnPoint();
    });

    expect(scrollTo).toHaveBeenCalledExactlyOnceWith({ top: 320, left: 0 });
  });
});

function renderWorkbench(path: string) {
  const router = memoryLocation({ path: `/app/studio/${DEMO_PROJECT_NAME}/${path}`, record: true });
  render(
    <Router hook={router.hook}>
      <StudioWorkbench />
    </Router>,
  );
  return router;
}

describe("工作台定位", () => {
  it("点击通知跨集定位，返回后等原集脚本就绪再恢复选中镜头和滚动", async () => {
    const router = renderWorkbench("episodes/1/shots");
    fireEvent.click(screen.getByRole("button", { name: /^E1S3/ }));
    const list = screen.getByTestId("studio-shot-list");
    list.scrollTop = 320;
    act(() => {
      useAppStore.getState().pushNotification("查看第 2 集", "info", { target: { kind: "episode", episode_id: 2 } });
    });
    expect(router.history.at(-1)).toMatch(/episodes\/1\/shots\?shot=E1S3$/);
    fireEvent.click(screen.getByRole("button", { name: /工作区通知/ }));
    fireEvent.click(await screen.findByRole("button", { name: "查看" }));
    expect(router.history.at(-1)).toMatch(/episodes\/2\/shots$/);

    const { currentScripts } = useProjectsStore.getState();
    act(() => useProjectsStore.setState({ currentScripts: {} }));
    list.scrollTop = 0;
    fireEvent.click(screen.getByRole("button", { name: "返回原处" }));
    expect(screen.getByTestId("studio-stage")).toHaveTextContent("正在加载本集脚本");
    expect(screen.getByTestId("studio-shot-list").scrollTop).toBe(0);

    act(() => useProjectsStore.setState({ currentScripts }));
    expect(screen.getByRole("button", { name: /^E1S3/, pressed: true })).toBeInTheDocument();
    expect(screen.getByTestId("studio-shot-list").scrollTop).toBe(320);
  });

  it("项目根重定向到首集后选中角色，检查器保留造型规范键", () => {
    const router = renderWorkbench("?asset=" + encodeURIComponent("character:爱丽丝/礼服%20蓝"));
    expect(router.history.at(-1)).toContain("/episodes/1/assets?");
    expect(screen.getByRole("button", { name: "爱丽丝", pressed: true })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "打开检查器" }));
    expect(screen.getByTestId("studio-inspector")).toHaveTextContent("爱丽丝/礼服%20蓝");
  });

  it("从分镜切到尚未写稿的集，结束加载并提示本集没有脚本", () => {
    renderWorkbench("episodes/1/shots");
    fireEvent.click(screen.getByRole("button", { name: /^第 2 集/ }));
    expect(screen.getByTestId("studio-stage")).toHaveTextContent("本集还没有脚本");
  });
});
