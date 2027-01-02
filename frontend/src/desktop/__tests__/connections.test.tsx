import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { API } from "@/api";
import { AccountRow } from "@/components/studio/shared/AccountRow";
import { AboutSettingsView } from "@/components/studio/system-settings/AboutSettingsView";
import { GeneralSettingsView } from "@/components/studio/system-settings/GeneralSettingsView";
import { StorageSettingsView } from "@/components/studio/system-settings/StorageSettingsView";
import { ExternalAgentSection } from "@/components/studio/system-settings/agent-access/ExternalAgentSection";
import { createRemoteCapabilities, probeErrors } from "../../../../desktop/src/shared/desktop-bridge";
import { getDesktopHost } from "../host";

const current = { id: "a", label: "Studio A", baseUrl: "https://a" };
const other = { id: "b", label: "Studio B", baseUrl: "https://b" };
function remote() {
  const connections = {
    list: vi.fn().mockResolvedValue([current, other]),
    probeRemote: vi.fn().mockResolvedValue({ ok: true, authEnabled: true }),
    switchToLocal: vi.fn(), switchToRemote: vi.fn(), remove: vi.fn(),
  };
  vi.stubGlobal("arcreelDesktop", {
    bridgeVersion: 1, os: "win32", mode: "remote", capabilities: createRemoteCapabilities(),
    window: { getChromeInsets: () => ({ left: 0, right: 138, height: 50 }) },
    target: { ...current, loopbackUrl: "http://127.0.0.1:12410" }, connections,
    app: {
      getVersions: async () => ({ releaseVersion: "1.0", engineVersion: "0.40" }),
      getUpdateState: async () => ({ status: "idle" }),
      onUpdateState: () => vi.fn(),
      restartToUpdate: async () => ({ blockedByActiveTasks: false }),
    },
  });
  return connections;
}
beforeEach(() => {
  vi.spyOn(API, "getAuthStatus").mockResolvedValue({ enabled: false });
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it("leaves the browser settings and account menu unchanged", async () => {
  expect(getDesktopHost()).toBeNull();
  render(<><GeneralSettingsView /><AccountRow global /></>);
  await userEvent.click(screen.getByTestId("lobby-account"));
  expect(await screen.findByText(/AUTH_ENABLED=true/)).toBeVisible();
  expect(screen.queryByText("工作区连接")).not.toBeInTheDocument();
  expect(screen.queryByText("管理连接…")).not.toBeInTheDocument();
});

it("keeps remote auth guidance and switches from the account popover", async () => {
  const connections = remote();
  render(<AccountRow global />);
  await userEvent.click(screen.getByTestId("lobby-account"));
  expect(await screen.findByText("远程 · Studio A")).toBeVisible();
  expect(screen.getByText(/AUTH_ENABLED/)).toBeVisible();
  expect(screen.getByText("管理连接…")).toHaveAttribute("href", "/app/settings?section=general#desktop-connections");
  await userEvent.click(await screen.findByText("Studio B"));
  expect(connections.switchToRemote).toHaveBeenCalledWith(other);
  await userEvent.click(screen.getByText("切回本机"));
  expect(connections.switchToLocal).toHaveBeenCalled();
});

it("probes, connects and removes workspaces without exposing local power controls", async () => {
  const connections = remote();
  const user = userEvent.setup();
  render(<GeneralSettingsView />);
  const card = within(await screen.findByRole("region", { name: "工作区连接" }));
  expect(screen.queryByRole("switch")).not.toBeInTheDocument();
  await user.type(card.getByLabelText("连接名称"), "C");
  await user.type(card.getByLabelText("远程实例地址"), "https://c");
  connections.probeRemote.mockResolvedValueOnce({ ok: false, error: probeErrors.timeout });
  await user.click(card.getByText("测试连接"));
  expect(await card.findByRole("alert")).toHaveTextContent("连接超时");
  connections.probeRemote.mockResolvedValueOnce({ ok: true, authEnabled: true, legacyVersion: "0.40.0" });
  await user.click(card.getByText("测试连接"));
  expect(await card.findByText(/0.40.0/)).toHaveTextContent("1.0.0");
  expect(connections.probeRemote).toHaveBeenCalledWith("https://c");
  expect(await card.findByRole("status")).toHaveTextContent("需要登录");
  connections.probeRemote.mockResolvedValueOnce({ ok: true, authEnabled: null });
  await user.click(card.getByText("测试连接"));
  expect(await card.findByRole("status")).toHaveTextContent("登录要求未知");
  await user.click(card.getByText("连接并切换"));
  expect(connections.switchToRemote).toHaveBeenCalledWith({ label: "C", baseUrl: "https://c" });
  expect(card.queryByText(/0.40.0/)).not.toBeInTheDocument();
  await user.click(card.getByText("切换"));
  expect(connections.switchToRemote).toHaveBeenLastCalledWith(other);
  connections.list.mockResolvedValue([current]);
  await user.click(card.getAllByText("删除")[1]);
  expect(connections.remove).toHaveBeenCalledWith("b");
  expect(card.queryByText("Studio B")).not.toBeInTheDocument();
  await user.click(card.getByText("切回本机"));
  expect(connections.switchToLocal).toHaveBeenCalled();
});

it("uses web diagnostics and the page origin for remote MCP", async () => {
  remote();
  vi.spyOn(API, "listApiKeys").mockResolvedValue([]);
  render(<><StorageSettingsView section="media-storage" /><AboutSettingsView /><ExternalAgentSection focusTokens={false} /></>);
  expect(screen.queryByText(/本地数据目录|打开日志目录|导出合并诊断包/)).not.toBeInTheDocument();
  await userEvent.click(screen.getByText("手动配置"));
  expect(screen.getByText(window.location.origin + "/mcp")).toBeVisible();
});

it("shows local diagnostics controls inside AboutSettingsView in local mode", async () => {
  const openLogsDir = vi.fn(async () => {});
  const exportBundle = vi.fn(async () => ({ savedPath: "/tmp/arcreel-diag.zip" }));
  vi.stubGlobal("arcreelDesktop", {
    bridgeVersion: 1, os: "darwin", mode: "local",
    capabilities: { appUpdater: true, localDiagnostics: true, revealFile: true },
    app: {
      getVersions: async () => ({ releaseVersion: "1.0", engineVersion: "0.40" }),
      getUpdateState: async () => ({ status: "idle" }),
      onUpdateState: () => vi.fn(),
      restartToUpdate: async () => ({ blockedByActiveTasks: false }),
    },
    diagnostics: { openLogsDir, exportBundle },
    fs: { revealInFileManager: vi.fn(async () => true) },
  });
  const user = userEvent.setup();
  render(<AboutSettingsView />);
  expect(screen.getByText("Beta")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "打开日志目录" }));
  expect(openLogsDir).toHaveBeenCalledOnce();
  await user.click(screen.getByRole("button", { name: "导出合并诊断包" }));
  expect(exportBundle).toHaveBeenCalledOnce();
  expect(await screen.findByRole("button", { name: "在访达中显示" })).toBeVisible();
});
