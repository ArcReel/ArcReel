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

describe("项目设置返回进入之前的工作台位置", () => {
  beforeEach(() => {
    sessionStorage.clear();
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
