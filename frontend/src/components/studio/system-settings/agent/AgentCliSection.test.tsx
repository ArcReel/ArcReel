import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { API } from "@/api";
import { LeaveGuardProvider, useConfirmLeave } from "@/components/shared/edit-unit/LeaveGuard";
import { StudioToastOverlay } from "@/components/studio/shared/StudioToastOverlay";
import { createDeferred } from "@/test/deferred";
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
  vi.useRealTimers();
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
  expect(screen.queryByRole("button", { name: /^安装/ })).not.toBeInTheDocument();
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
  const cancelled = { ...missing, job: { ...job, phase: "cancelled" } } as const;
  const list = vi.spyOn(API, "listAgentCliStatuses").mockResolvedValueOnce({ engines: [missing] })
    .mockResolvedValue({ engines: [cancelled] });
  const start = vi.spyOn(API, "startAgentCliJob").mockResolvedValue(job);
  const cancel = vi.spyOn(API, "cancelAgentCliJob").mockResolvedValue({ ...job, phase: "cancelled" });
  const view = render(<><StudioToastOverlay /><AgentCliSection /></>);
  const card = await screen.findByRole("article", { name: "codex" });
  fireEvent.click(within(card).getByRole("button", { name: "安装" }));
  expect(await screen.findByText("正在下载安装程序")).toBeVisible();
  expect(start).toHaveBeenCalledWith("codex", "install");
  expect(screen.getByRole("button", { name: "配置路径" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "取消" }));
  expect(await screen.findByText("操作已取消")).toBeVisible();
  expect(cancel).toHaveBeenCalledWith("codex", "one");
  expect(screen.getByRole("article", { name: "codex" })).not.toHaveTextContent("操作已取消");
  view.unmount();

  const refresh = createDeferred<{ engines: CliEngineStatus[] }>();
  list.mockReturnValueOnce(refresh.promise);
  render(<AgentCliSection />);
  expect(screen.getByRole("article", { name: "codex" })).not.toHaveTextContent("操作已取消");
  await act(async () => refresh.resolve({ engines: [{ ...cancelled, installed: true, version: "2.0" }] }));
  expect(screen.getByText("2.0")).toBeVisible();
  expect(screen.queryByText("操作已取消")).not.toBeInTheDocument();
});

it("finishes the remount probe without rolling back a faster job poll", async () => {
  vi.useFakeTimers();
  const job = { action: "install", id: "cached", phase: "download", error: null } as const;
  const current = engine("codex", { job });
  const refresh = createDeferred<{ engines: CliEngineStatus[] }>();
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValueOnce({ engines: [current, engine("claude_code")] })
    .mockReturnValueOnce(refresh.promise);
  vi.spyOn(API, "getAgentCliJob").mockResolvedValue({ ...job, phase: "install" });
  const first = render(<AgentCliSection />);
  await act(async () => {});
  first.unmount();

  const onLoaded = vi.fn();
  render(<AgentCliSection onLoaded={onLoaded} />);
  await act(async () => vi.advanceTimersByTimeAsync(800));
  expect(screen.getByText("正在安装")).toBeVisible();
  await act(async () => refresh.resolve({ engines: [
    { ...current, version: "1.0" },
    engine("claude_code", { job: { ...job, id: "other" } }),
  ] }));

  expect(onLoaded).toHaveBeenCalledWith(true);
  expect(screen.getByRole("button", { name: "刷新探测" })).toBeEnabled();
  expect(screen.getByText("1.0")).toBeVisible();
  expect(screen.getByRole("article", { name: "codex" })).toHaveTextContent("正在安装");
  expect(screen.getByRole("article", { name: "claude_code" })).toHaveTextContent("正在下载安装程序");
});

it("resumes polling after remount and refreshes the version after publication", async () => {
  const job = { action: "update", id: "two", phase: "verify", error: null } as const;
  const current = engine("codex", { can_install: true, installed: true, job, version: "1.0" });
  const completed = { ...job, phase: "completed" } as const;
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValueOnce({ engines: [current] })
    .mockReturnValueOnce(new Promise(() => {}))
    .mockResolvedValue({ engines: [{ ...current, version: "2.0", job: completed }] });
  vi.spyOn(API, "getAgentCliJob").mockResolvedValue(completed);
  const first = render(<AgentCliSection />);
  expect(await screen.findByText("正在验证版本")).toBeVisible();
  first.unmount();
  const onLoaded = vi.fn();
  render(<AgentCliSection onLoaded={onLoaded} />);
  expect(await screen.findByText("2.0", {}, { timeout: 3000 })).toBeVisible();
  await waitFor(() => expect(onLoaded).toHaveBeenCalledWith(true));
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

it("shows Harness configuration without fetching or rendering obsolete runtime limits", async () => {
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({ engines: [engine("codex")] });
  const config = vi.spyOn(API, "getSystemConfig");
  render(<AgentConfigTab />);
  expect(await screen.findByText("codex")).toBeVisible();
  expect(screen.queryByRole("spinbutton")).not.toBeInTheDocument();
  expect(screen.queryByText("运行设置")).not.toBeInTheDocument();
  expect(config).not.toHaveBeenCalled();
});
