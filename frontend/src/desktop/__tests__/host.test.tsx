import { afterEach, expect, it, vi } from "vitest";
import { render, renderHook, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { setThemePreference } from "@/theme";
import { GeneralSettingsView } from "@/components/studio/system-settings/GeneralSettingsView";
import { getDesktopHost, useDesktopChromeInsets } from "../host";
import { DesktopVersions, DataDirectory } from "../DesktopSettings";
import { DesktopTitleBar } from "../DesktopTitleBar";

function install() {
  const host = {
    bridgeVersion: 1, os: "darwin", mode: "local",
    capabilities: { windowChrome: true, keepAwake: true, appUpdater: true },
    window: { getChromeInsets: () => ({ left: 78, right: 0, height: 38 }), setTheme: vi.fn(), onNavigateRequest: vi.fn() },
    app: {
      getVersions: async () => ({ releaseVersion: "1.0", engineVersion: "0.40" }),
      getUpdateState: async () => ({ status: "ready", version: "1.1" }),
      onUpdateState: () => vi.fn(),
      restartToUpdate: async () => ({ blockedByActiveTasks: true }),
    },
    settings: { getKeepAwakeEnabled: async () => true, setKeepAwakeEnabled: vi.fn(async () => {}) },
    fs: {
      getDataDirInfo: async () => ({ path: "/data", freeBytes: 2 ** 30, isOneDrive: true }),
      pickDirectory: async () => "/other",
      changeDataDir: vi.fn(async () => ({ ok: true })),
    },
  };
  vi.stubGlobal("arcreelDesktop", host);
  return host;
}

afterEach(() => {
  vi.unstubAllGlobals();
  Reflect.deleteProperty(navigator, "windowControlsOverlay");
});

it("leaves web and incompatible bridges alone", () => {
  expect(getDesktopHost()).toBeNull();
  vi.stubGlobal("arcreelDesktop", { bridgeVersion: 2 });
  expect(getDesktopHost()).toBeNull();
});
it("receives updates, synchronizes native themes and blocks a busy restart", async () => {
  const user = userEvent.setup();
  const host = install();
  render(<><DesktopTitleBar /><DesktopVersions desktop={getDesktopHost()!} /></>);
  expect(await screen.findByText("引擎版本 0.40")).toBeVisible();
  expect(screen.getByRole("banner")).toHaveStyle({ paddingLeft: "78px" });
  setThemePreference("light");
  expect(host.window.setTheme).toHaveBeenCalledWith("light", false);
  await user.click(await screen.findByRole("button", { name: "重启并更新" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("仍有任务");
});
it("measures the Windows titlebar overlay", () => {
  install().os = "win32";
  const overlay = Object.assign(new EventTarget(), { getTitlebarAreaRect: () => ({ x: 0, width: window.innerWidth - 156, height: 38 }) });
  Object.defineProperty(navigator, "windowControlsOverlay", { value: overlay, configurable: true });
  const { result } = renderHook(useDesktopChromeInsets);
  expect(result.current.right).toBe(156);
});
it("hides server login advice and persists the power setting", async () => {
  const user = userEvent.setup();
  const host = install();
  render(<GeneralSettingsView />);
  expect(screen.queryByText(/AUTH_ENABLED/)).not.toBeInTheDocument();
  await user.click(await screen.findByRole("switch"));
  expect(host.settings.setKeepAwakeEnabled).toHaveBeenCalledWith(false);
});
it("shows free space and sync warnings and confirms a change before restarting", async () => {
  const user = userEvent.setup();
  const host = install();
  render(<DataDirectory desktop={getDesktopHost()!} />);
  expect(await screen.findByText("可用空间 1 GiB")).toBeVisible();
  expect(screen.getByRole("alert")).toHaveTextContent("OneDrive");
  await user.click(screen.getByRole("button", { name: "更改目录" }));
  expect(await screen.findByRole("alertdialog")).toHaveTextContent("历史项目不会自动搬迁");
  expect(host.fs.changeDataDir).not.toHaveBeenCalled();
});
