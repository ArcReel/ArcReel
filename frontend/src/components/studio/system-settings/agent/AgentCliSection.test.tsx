import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { API } from "@/api";
import { LeaveGuardProvider, useConfirmLeave } from "@/components/shared/edit-unit/LeaveGuard";
import type { CliEngineStatus } from "@/types";
import { AgentCliSection } from "./AgentCliSection";
import { AgentConfigTab } from "./AgentConfigTab";

function engine(name: string, overrides: Partial<CliEngineStatus> = {}): CliEngineStatus {
  return {
    engine_kind: name,
    display_name: name,
    installed: false,
    resolved_path: null,
    real_path: null,
    resolved_source: "none",
    explicit_path: null,
    version: null,
    manual_install_hint: `npm install -g ${name}`,
    ...overrides,
  };
}

afterEach(() => {
  vi.restoreAllMocks();
});

it("renders detected host CLI path and manual install hint for missing CLIs", async () => {
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({
    engines: [
      engine("claude_code", {
        display_name: "Claude Code",
        installed: true,
        resolved_path: "/usr/local/bin/claude",
        real_path: "/usr/local/bin/claude",
        resolved_source: "path",
        version: "2.1.0",
      }),
      engine("codex", {
        display_name: "Codex",
        installed: false,
        manual_install_hint: "npm install -g @openai/codex",
      }),
    ],
  });

  render(<AgentCliSection />);
  expect(await screen.findByText("/usr/local/bin/claude")).toBeInTheDocument();
  expect(screen.getByText("npm install -g @openai/codex")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "安装托管版本" })).not.toBeInTheDocument();
});

it("keeps the edited path when save-and-leave fails and permits a successful retry", async () => {
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({ engines: [engine("codex")] });
  const save = vi.spyOn(API, "setAgentCliPath")
    .mockRejectedValueOnce(new Error("missing"))
    .mockResolvedValue(engine("codex"));
  const left = vi.fn();
  function Navigation() {
    const confirmLeave = useConfirmLeave();
    return <button onClick={() => confirmLeave(left)}>leave</button>;
  }
  render(
    <LeaveGuardProvider>
      <AgentCliSection />
      <Navigation />
    </LeaveGuardProvider>,
  );
  const leave = screen.getByText("leave");
  fireEvent.click(await screen.findByRole("button", { name: "配置路径" }));
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "/opt/bin/codex" } });
  fireEvent.click(leave);
  const guard = await screen.findByRole("alertdialog", { name: "有未保存的修改" });
  await act(async () => { fireEvent.click(within(guard).getByRole("button", { name: "保存并离开" })); });
  expect(left).not.toHaveBeenCalled();
  expect(save).toHaveBeenCalledWith("codex", "/opt/bin/codex");
  fireEvent.click(leave);
  fireEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "保存并离开" }));
  await act(async () => {});
  expect(left).toHaveBeenCalledTimes(1);
});

it("shows Harness configuration without fetching or rendering obsolete runtime limits", async () => {
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({ engines: [engine("codex")] });
  const config = vi.spyOn(API, "getSystemConfig");
  render(<AgentConfigTab />);
  expect(await screen.findByText("codex")).toBeVisible();
  expect(screen.queryByRole("spinbutton")).not.toBeInTheDocument();
  expect(screen.queryByText("运行设置")).not.toBeInTheDocument();
  expect(config).not.toHaveBeenCalled();
});
