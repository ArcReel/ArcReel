import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";

import { useProjectSettingsReturn, useReturnTo, useTrackReturnTo } from "./return-to";

function App() {
  useTrackReturnTo();
  const goBack = useReturnTo();
  return (
    <button type="button" onClick={goBack}>
      返回
    </button>
  );
}

function ProjectSettingsApp({ projectName }: { projectName: string }) {
  useTrackReturnTo();
  const goBack = useProjectSettingsReturn(projectName);
  return (
    <button type="button" onClick={goBack}>
      返回
    </button>
  );
}

function renderAt(path: string, app = <App />) {
  const location = memoryLocation({ path, record: true });
  render(<Router hook={location.hook}>{app}</Router>);
  return location;
}

describe("返回进入之前的页面", () => {
  beforeEach(() => {
    sessionStorage.clear();
  });

  it("从工作台进入设置，切换分区后返回仍回到工作台原来的位置", async () => {
    const user = userEvent.setup();
    const { navigate, history } = renderAt("/app/projects/demo/episodes/1?view=board");

    act(() => navigate("/app/settings?section=usage"));
    act(() => navigate("/app/settings?section=general", { replace: true }));
    await user.click(screen.getByRole("button", { name: "返回" }));

    expect(history.at(-1)).toBe("/app/projects/demo/episodes/1?view=board");
  });

  it("先去过工作台、再从大厅进入设置，返回回到大厅", async () => {
    const user = userEvent.setup();
    const { navigate, history } = renderAt("/app/projects/demo");

    act(() => navigate("/app/projects"));
    act(() => navigate("/app/settings"));
    await user.click(screen.getByRole("button", { name: "返回" }));

    expect(history.at(-1)).toBe("/app/projects");
  });

  it("直接打开设置时返回项目大厅", async () => {
    const user = userEvent.setup();
    const { history } = renderAt("/app/settings?section=about");

    await user.click(screen.getByRole("button", { name: "返回" }));

    expect(history.at(-1)).toBe("/app/projects");
  });

  it("只做重定向的演示项目设置地址不作为返回目标", async () => {
    const user = userEvent.setup();
    const { navigate, history } = renderAt("/app/projects");

    act(() => navigate("/app/projects/onboarding_demo/settings"));
    act(() => navigate("/app/settings", { replace: true }));
    await user.click(screen.getByRole("button", { name: "返回" }));

    expect(history.at(-1)).toBe("/app/projects");
  });
});

describe("项目设置返回进入之前的工作台位置", () => {
  beforeEach(() => {
    sessionStorage.clear();
  });

  it("中途去过全局设置和旧的项目文件地址，仍回到进入前的单集视图", async () => {
    const user = userEvent.setup();
    const { navigate, history } = renderAt("/app/projects/My%20Demo/episodes/2?view=edit", <ProjectSettingsApp projectName="My Demo" />);

    act(() => navigate("/app/settings?section=usage"));
    act(() => navigate("/app/projects/My%20Demo/files"));
    act(() => navigate("/app/projects/My%20Demo/settings?tab=files", { replace: true }));
    await user.click(screen.getByRole("button", { name: "返回" }));

    expect(history.at(-1)).toBe("/app/projects/My Demo/episodes/2?view=edit");
  });

  it.each([
    ["demo", "/app/projects/Demo/episodes/1", "/app/projects/demo"],
    ["Demo", "/app/projects/Demo/episodes/1?view=grid", "/app/projects/Demo/episodes/1?view=grid"],
    ["Demo", "/app/projects/Demo?tab=info", "/app/projects/Demo?tab=info"],
  ])("preserves project identity and query when returning to %s from %s", async (projectName, path, expected) => {
    const { navigate, history } = renderAt(path, <ProjectSettingsApp projectName={projectName} />);
    act(() => navigate(`/app/projects/${projectName}/settings`));
    await userEvent.click(screen.getByRole("button", { name: "返回" }));
    expect(history.at(-1)).toBe(expected);
  });

  it("最近的工作台位置属于其他项目时回到本项目首页", async () => {
    const user = userEvent.setup();
    const { navigate, history } = renderAt("/app/projects/other/episodes/2", <ProjectSettingsApp projectName="demo" />);

    act(() => navigate("/app/projects/demo/settings"));
    await user.click(screen.getByRole("button", { name: "返回" }));

    expect(history.at(-1)).toBe("/app/projects/demo");
  });
});
