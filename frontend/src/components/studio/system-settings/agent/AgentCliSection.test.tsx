import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { API } from "@/api";
import { LeaveGuardProvider, useConfirmLeave } from "@/components/shared/edit-unit/LeaveGuard";
import { StudioToastOverlay } from "@/components/studio/shared/StudioToastOverlay";
import { useHarnessStatusStore } from "@/stores/harness-status-store";
import { useAuthStore } from "@/stores/auth-store";
import { AgentSettingsView } from "../AgentSettingsView";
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
  useHarnessStatusStore.getState().reset();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

it("keeps paths in the dialog and offers manual install instructions on the card", async () => {
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({
    engines: [
      engine("claude_code", {
        display_name: "Claude Code",
        installed: true,
        resolved_path: "/usr/local/bin/claude",
        real_path: "/usr/local/bin/claude",
        resolved_source: "path",
        version: "2.1.0",
        checked_at: new Date().toISOString(),
      }),
      engine("codex", {
        display_name: "Codex",
        installed: false,
        manual_install_hint: "npm install -g @openai/codex",
      }),
    ],
  });

  render(<AgentCliSection />);
  const card = await screen.findByRole("article", { name: "Claude Code" });
  expect(card).toHaveTextContent("系统已安装");
  expect(screen.queryByText("/usr/local/bin/claude")).not.toBeInTheDocument();
  expect(screen.getByText("npm install -g @openai/codex")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /^安装/ })).not.toBeInTheDocument();
  fireEvent.click(within(card).getByRole("button", { name: "配置路径" }));
  const dialog = within(await screen.findByRole("dialog", { name: "配置 Claude Code 路径" }));
  expect(dialog.getByText("当前使用路径")).toBeVisible();
  expect(dialog.getByText("/usr/local/bin/claude")).toBeVisible();
  expect(dialog.getByRole("textbox", { name: "自定义程序路径" })).toHaveValue("");
  fireEvent.click(dialog.getByRole("button", { name: "取消" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  const codex = within(screen.getByRole("article", { name: "Codex" }));
  fireEvent.click(codex.getByRole("button", { name: "配置路径" }));
  const next = within(await screen.findByRole("dialog", { name: "配置 Codex 路径" }));
  expect(next.queryByText("当前使用路径")).not.toBeInTheDocument();
  expect(next.getByRole("textbox")).not.toHaveAttribute("placeholder", "/usr/local/bin/claude");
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
  expect(await screen.findByText("正在下载")).toBeVisible();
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
  await act(async () => refresh.resolve({ engines: [{ ...cancelled, installed: true, version: "2.0", checked_at: new Date().toISOString() }] }));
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
  expect(screen.getByRole("button", { name: "检查更新" })).toBeEnabled();
  expect(screen.getByText("1.0")).toBeVisible();
  expect(screen.getByRole("article", { name: "codex" })).toHaveTextContent("正在安装");
  expect(screen.getByRole("article", { name: "claude_code" })).toHaveTextContent("正在下载");
});

it("resumes polling after remount and refreshes the version after publication", async () => {
  const job = { action: "update", id: "two", phase: "verify", error: null } as const;
  const current = engine("codex", { can_install: true, installed: true, job, version: "1.0", checked_at: new Date().toISOString() });
  const completed = { ...job, phase: "completed" } as const;
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValueOnce({ engines: [current] })
    .mockReturnValueOnce(new Promise(() => {}))
    .mockResolvedValue({ engines: [{ ...current, version: "2.0", job: completed }] });
  vi.spyOn(API, "getAgentCliJob").mockResolvedValue(completed);
  const first = render(<AgentCliSection />);
  expect(await screen.findByText("正在验证")).toBeVisible();
  first.unmount();
  const onLoaded = vi.fn();
  render(<><StudioToastOverlay /><AgentCliSection onLoaded={onLoaded} /></>);
  expect(await screen.findByText("2.0", {}, { timeout: 3000 })).toBeVisible();
  await waitFor(() => expect(onLoaded).toHaveBeenCalledWith(true));
  expect(screen.queryByRole("button", { name: "更新" })).not.toBeInTheDocument();
  expect(screen.getByText("codex 已更新")).toBeVisible();
});

it("explains timeouts and permits an update retry", async () => {
  const job = { action: "update", id: "three", phase: "failed", error: "timeout" } as const;
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({ engines: [engine("acp", { installed: true, can_install: true, job })] });
  vi.spyOn(API, "checkAgentCliUpdates").mockRejectedValue(new Error("offline"));
  const retry = vi.spyOn(API, "startAgentCliJob").mockResolvedValue({ ...job, phase: "install", error: null });
  render(<AgentCliSection />);
  expect(await screen.findByRole("alert")).toHaveTextContent("操作超时");
  fireEvent.click(screen.getByRole("button", { name: "重试" }));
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

it("checks upstream on demand and only offers an update when a newer version exists", async () => {
  const current = engine("codex", {
    installed: true, can_install: true, resolved_source: "managed", version: "1.0",
    checked_at: new Date().toISOString(), update_status: "up_to_date",
  });
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({ engines: [current] });
  const pending = createDeferred<{ engines: CliEngineStatus[] }>();
  const check = vi.spyOn(API, "checkAgentCliUpdates").mockReturnValue(pending.promise);
  const start = vi.spyOn(API, "startAgentCliJob").mockResolvedValue({
    action: "update", phase: "download", id: "latest", error: null,
  });
  render(<AgentCliSection />);
  expect(await screen.findByText("已是最新")).toBeVisible();
  expect(check).not.toHaveBeenCalled();
  expect(screen.queryByRole("button", { name: "更新" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "检查更新" }));
  expect(check).toHaveBeenCalledWith({ force: true });
  expect(screen.getByRole("button", { name: "正在检查…" })).toBeDisabled();
  await act(async () => pending.resolve({ engines: [{
    ...current, update_status: "update_available", latest_version: "2.0",
  }] }));
  expect(screen.getByText("1.0")).toBeVisible();
  expect(screen.getByText("→ 2.0")).toBeVisible();
  expect(screen.getByText("有新版本")).toBeVisible();
  const row = within(screen.getByRole("article"));
  expect(row.getAllByRole("button").map(button => button.textContent)).toEqual(["更新", "配置路径"]);
  fireEvent.click(row.getByRole("button", { name: "更新" }));
  expect(await row.findByText("正在下载")).toBeVisible();
  expect(start).toHaveBeenCalledWith("codex", "update");
});

it("shows local status immediately and shares an automatic check without rolling back a poll", async () => {
  vi.useFakeTimers();
  const job = { action: "update", phase: "download", id: "active", error: null } as const;
  const current = engine("codex", { installed: true, can_install: true, version: "1.0", job });
  const pending = createDeferred<{ engines: CliEngineStatus[] }>();
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({ engines: [current] });
  const check = vi.spyOn(API, "checkAgentCliUpdates").mockReturnValue(pending.promise);
  vi.spyOn(API, "getAgentCliJob").mockResolvedValue({ ...job, phase: "publish" });
  render(<AgentCliSection />);
  await act(async () => {});
  expect(screen.getByText("正在下载")).toBeVisible();
  void useHarnessStatusStore.getState().checkUpdates({ force: false });
  expect(check).toHaveBeenCalledExactlyOnceWith({ force: false });
  await act(async () => vi.advanceTimersByTimeAsync(800));
  await act(async () => pending.resolve({ engines: [current] }));
  expect(screen.getByText("正在切换版本")).toBeVisible();
  expect(screen.getByRole("button", { name: "取消" })).toBeDisabled();
});

it("keeps the auxiliary model card separate from the last Harness", async () => {
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({ engines: [engine("Pi")] });
  render(<AgentSettingsView section="agent-harness" />);
  const list = screen.getByRole("region", { name: "Harness 状态" });
  expect(await within(list).findByRole("article", { name: "Pi" })).toBeVisible();
  const auxiliary = screen.getByRole("region", { name: "辅助文本模型" });
  expect(list.parentElement).toHaveClass("flex", "flex-col", "gap-6");
  expect(list.nextElementSibling).toBe(auxiliary);
  expect(within(auxiliary).getByRole("link")).toHaveAttribute("href", "/app/settings?section=default-models");
});

it("drops cached and pending checks on a session change", async () => {
  const pending = createDeferred<{ engines: CliEngineStatus[] }>();
  vi.spyOn(API, "checkAgentCliUpdates").mockReturnValue(pending.promise);
  const store = useHarnessStatusStore.getState();
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({ engines: [engine("codex")] });
  await store.loadStatus();
  const check = store.checkUpdates({ force: true });
  useAuthStore.setState(state => ({ sessionVersion: state.sessionVersion + 1 }));
  pending.resolve({ engines: [engine("pi")] });
  await check;
  expect(useHarnessStatusStore.getState()).toMatchObject({ engines: [], initialized: false, checkingUpdates: false });
});

it("checks again when the server no longer has a cached version and explains manual updates", async () => {
  const local = engine("pi", {
    installed: true, resolved_source: "explicit", version: "1.0",
    explicit_path: "/opt/pi", resolved_path: "/opt/pi",
  });
  const nowIso = new Date().toISOString();
  vi.spyOn(API, "listAgentCliStatuses")
    .mockResolvedValueOnce({ engines: [{ ...local, checked_at: nowIso, update_status: "up_to_date" }] })
    .mockResolvedValue({ engines: [local] });
  const check = vi.spyOn(API, "checkAgentCliUpdates").mockResolvedValue({ engines: [{
    ...local, latest_version: "2.0", update_status: "update_available", checked_at: nowIso,
  }] });
  const first = render(<AgentCliSection />);
  expect(await screen.findByText("全部已是最新")).toBeVisible();
  first.unmount();
  render(<AgentCliSection />);
  expect(await screen.findByText("当前使用自定义路径，请手动更新该程序")).toBeVisible();
  expect(check).toHaveBeenCalledExactlyOnceWith({ force: false, signal: undefined });
  expect(screen.queryByRole("button", { name: "更新" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "配置路径" }));
  expect(await screen.findByRole("textbox")).toHaveValue("/opt/pi");
  fireEvent.click(screen.getByRole("button", { name: "恢复自动检测" }));
  expect(screen.getByRole("textbox")).toHaveValue("");
});

it("rechecks expired failed cache entries and preserves newer in_use when an older check finishes", async () => {
  const expired = new Date(Date.now() - 120_000).toISOString();
  const stale = engine("pi", {
    installed: true, version: "1.0", in_use: false, update_status: "check_failed", checked_at: expired,
  });
  vi.spyOn(API, "listAgentCliStatuses")
    .mockResolvedValueOnce({ engines: [stale] })
    .mockResolvedValueOnce({ engines: [{ ...stale, in_use: true }] });
  const slowCheck = createDeferred<{ engines: CliEngineStatus[] }>();
  const check = vi.spyOn(API, "checkAgentCliUpdates").mockReturnValueOnce(slowCheck.promise);

  await useHarnessStatusStore.getState().loadStatus();
  const pending = useHarnessStatusStore.getState().checkUpdates({ force: false });
  expect(check).toHaveBeenCalledOnce();
  await useHarnessStatusStore.getState().loadStatus();
  expect(useHarnessStatusStore.getState().engines[0]?.in_use).toBe(true);

  slowCheck.resolve({ engines: [{
    ...stale, in_use: false, latest_version: "2.0", update_status: "update_available", checked_at: new Date().toISOString(),
  }] });
  await pending;
  expect(useHarnessStatusStore.getState().engines[0]).toMatchObject({
    in_use: true,
    latest_version: "2.0",
    update_status: "update_available",
  });
});

it("distinguishes bundled and system updates and shows the install diagnostic", async () => {
  const update = {
    installed: true, can_install: true, version: "1.0", update_status: "update_available",
    checked_at: new Date().toISOString(),
  } as const;
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({ engines: [
    engine("pi", { ...update, resolved_source: "bundled" }),
    engine("acp", { ...update, resolved_source: "path", can_install: false, manual_install_hint: "install.ps1" }),
    engine("codex", { ...update, resolved_source: "path" }),
    engine("claude_code", {
      can_install: true,
      job: { action: "install", id: "failure", phase: "failed", error: "install", detail: "curl: proxy blocked" },
    }),
  ] });
  render(<AgentCliSection />);
  const pi = within(await screen.findByRole("article", { name: "pi" }));
  expect(pi.getByText("桌面版内置")).toBeVisible();
  expect(screen.getByRole("article", { name: "acp" })).toHaveTextContent("后台自动更新");
  expect(screen.queryByText("install.ps1")).not.toBeInTheDocument();
  expect(pi.getByRole("button", { name: "更新" })).toBeEnabled();
  expect(screen.getByRole("article", { name: "codex" })).toHaveTextContent("保留系统版本");
  expect(screen.getByRole("alert")).toHaveTextContent("curl: proxy blocked");
  expect(screen.getByRole("alert")).toHaveTextContent("代理");
});
