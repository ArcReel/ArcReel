import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { API } from "@/api";
import { LeaveGuardProvider, useConfirmLeave } from "@/components/shared/edit-unit/LeaveGuard";
import type { CliEngineStatus } from "@/types";
import { AgentCliSection } from "./AgentCliSection";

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

it("starts a managed install and cancels only the displayed job", async () => {
  const job = { action: "install", id: "one", phase: "download", error: null } as const;
  const missing = engine("codex", { can_install: true });
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({ engines: [missing] });
  const start = vi.spyOn(API, "startAgentCliJob").mockResolvedValue(job);
  const cancel = vi.spyOn(API, "cancelAgentCliJob").mockResolvedValue({ ...job, phase: "cancelled" });
  render(<AgentCliSection />);
  fireEvent.click(await screen.findByRole("button", { name: "安装" }));
  expect(await screen.findByText("正在下载安装程序")).toBeVisible();
  expect(start).toHaveBeenCalledWith("codex", "install");
  expect(screen.getByRole("button", { name: "配置路径" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "取消" }));
  expect(await screen.findByText("操作已取消")).toBeVisible();
  expect(cancel).toHaveBeenCalledWith("codex", "one");
});

it("resumes polling after remount and refreshes the version after publication", async () => {
  const job = { action: "update", id: "two", phase: "verify", error: null } as const;
  const current = engine("codex", { can_install: true, installed: true, job, version: "1.0" });
  const completed = { ...job, phase: "completed" } as const;
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValueOnce({ engines: [current] })
    .mockResolvedValue({ engines: [{ ...current, version: "2.0", job: completed }] });
  vi.spyOn(API, "getAgentCliJob").mockResolvedValue(completed);
  render(<AgentCliSection />);
  expect(await screen.findByText("正在验证版本")).toBeVisible();
  expect(await screen.findByText("2.0", {}, { timeout: 3000 })).toBeVisible();
  expect(screen.getByRole("button", { name: "更新" })).toBeEnabled();
});

it("explains timeouts and permits an update retry", async () => {
  const job = { action: "update", id: "three", phase: "failed", error: "timeout" } as const;
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({ engines: [engine("acp", { installed: true, can_install: true, job })] });
  const retry = vi.spyOn(API, "startAgentCliJob").mockResolvedValue({ ...job, phase: "install", error: null });
  render(<AgentCliSection />);
  expect(await screen.findByRole("alert")).toHaveTextContent("操作超时");
  fireEvent.click(screen.getByRole("button", { name: "更新" }));
  expect(await screen.findByText("正在安装")).toBeVisible();
  expect(retry).toHaveBeenCalledWith("acp", "update");
});
