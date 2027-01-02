import { afterEach, expect, it, vi } from "vitest";
import { act, render, renderHook, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { setThemePreference } from "@/theme";
import { GeneralSettingsView } from "@/components/studio/system-settings/GeneralSettingsView";
import { getDesktopHost, useDesktopChromeTop, useGlobalShellClass, useTopBarChrome } from "../host";
import { DesktopVersions, DataDirectory } from "../DesktopSettings";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { DesktopUpdatePill, DesktopWindowBridge } from "../DesktopWindowBridge";

function install() {
  const host = {
    bridgeVersion: 1, os: "darwin", mode: "local",
    capabilities: { windowChrome: true, keepAwake: true, appUpdater: true },
    window: { getChromeInsets: () => ({ left: 92, right: 0, height: 50 }), setTheme: vi.fn(), onNavigateRequest: vi.fn() },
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
  render(<DesktopVersions desktop={getDesktopHost()!} />);
  expect(await screen.findByText("引擎版本 0.40")).toBeVisible();
  setThemePreference("light");
  expect(host.window.setTheme).toHaveBeenCalledWith("light", false);
  await user.click(await screen.findByRole("button", { name: "重启并更新" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("仍有任务");
});
it("keeps the bridge invisible and routes native requests and the update pill", async () => {
  const host = install();
  const router = memoryLocation({ path: "/app/studio", record: true });
  const { container } = render(<Router hook={router.hook}>
    <DesktopWindowBridge /><DesktopUpdatePill />
  </Router>);
  expect(container.querySelector('[data-desktop-chrome="1"]')).toHaveAttribute("hidden");
  expect(screen.queryByRole("banner")).not.toBeInTheDocument();
  expect(screen.queryByText("本机")).not.toBeInTheDocument();
  act(() => {
    host.window.onNavigateRequest.mock.calls[0][0]("/app/assets");
  });
  expect(router.history.at(-1)).toBe("/app/assets");
  await userEvent.click(await screen.findByRole("button", { name: /更新已就绪/ }));
  expect(router.history.at(-1)).toBe("/app/settings?section=about");
});
it("keeps inactive updates off the header", async () => {
  const host = install();
  host.app.getUpdateState = async () => ({ status: "downloading", version: "1.1" });
  await act(async () => { render(<DesktopUpdatePill />); });
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
});
it("keeps web gutters and glass headers when native chrome is absent", () => {
  expect(renderHook(useDesktopChromeTop).result.current).toBe(0);
  expect(renderHook(useGlobalShellClass).result.current).toBe("surface-canvas flex h-dvh flex-col gap-2 overflow-hidden p-2");
  for (const shell of ["global", "studio"] as const) {
    expect(renderHook(() => useTopBarChrome(shell)).result.current).toEqual({
      className: "glass-surface h-[52px] rounded-[1.125rem]",
    });
  }
});
it("reserves traffic lights in both global and studio headers", () => {
  install();
  expect(renderHook(useDesktopChromeTop).result.current).toBe(50);
  expect(renderHook(useGlobalShellClass).result.current).toBe("surface-canvas flex h-dvh flex-col gap-0 overflow-hidden px-[8px] pb-[8px] pt-0");
  expect(renderHook(() => useTopBarChrome("global")).result.current).toEqual({
    "data-desktop-drag": true, className: "h-[50px] -mx-[8px]", style: { paddingLeft: 92, paddingRight: 16 },
  });
  expect(renderHook(() => useTopBarChrome("studio")).result.current).toEqual({
    "data-desktop-drag": true, className: "h-[50px] col-span-full -mx-(--studio-gap)", style: { paddingLeft: 92, paddingRight: 16 },
  });
});
it("reserves no titlebar when the desktop host disables window chrome", () => {
  install().capabilities.windowChrome = false;
  expect(renderHook(useDesktopChromeTop).result.current).toBe(0);
});
it("tracks the Windows titlebar height and falls back to native insets during empty measurements", () => {
  const host = install();
  host.os = "win32";
  const rect = { x: 0, width: 0, height: 0 };
  const overlay = Object.assign(new EventTarget(), { getTitlebarAreaRect: () => rect });
  Object.defineProperty(navigator, "windowControlsOverlay", { value: overlay, configurable: true });
  const { result } = renderHook(useDesktopChromeTop);
  expect(result.current).toBe(50);

  rect.width = window.innerWidth - 138;
  rect.height = 56;
  act(() => { overlay.dispatchEvent(new Event("geometrychange")); });
  expect(result.current).toBe(56);

  rect.height = 0;
  act(() => { overlay.dispatchEvent(new Event("geometrychange")); });
  expect(result.current).toBe(50);
});
it.each(["global", "studio"] as const)("tracks Windows controls in the %s header", shell => {
  const host = install();
  host.os = "win32";
  host.window.getChromeInsets = () => ({ left: 0, right: 138, height: 50 });
  let width = 0;
  const overlay = Object.assign(new EventTarget(), { getTitlebarAreaRect: () => ({ x: 0, width, height: 50 }) });
  Object.defineProperty(navigator, "windowControlsOverlay", { value: overlay, configurable: true });
  const { result } = renderHook(() => useTopBarChrome(shell));
  expect(result.current).toEqual({
    "data-desktop-drag": true,
    className: shell === "global" ? "h-[50px] -mx-[8px]" : "h-[50px] col-span-full -mx-(--studio-gap)",
    style: { paddingLeft: 16, paddingRight: 154 },
  });
  width = window.innerWidth - 120;
  act(() => { overlay.dispatchEvent(new Event("geometrychange")); });
  expect(result.current.style).toEqual({ paddingLeft: 16, paddingRight: 154 });
  width = window.innerWidth - 156;
  act(() => { overlay.dispatchEvent(new Event("geometrychange")); });
  expect(result.current.style).toEqual({ paddingLeft: 16, paddingRight: 172 });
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

it("explains the environment override instead of offering a change that cannot persist", async () => {
  const host = install();
  host.fs.getDataDirInfo = async () => ({ path: "/env", freeBytes: 1, isOneDrive: false, overriddenByEnv: true });
  render(<DataDirectory desktop={getDesktopHost()!} />);
  expect(await screen.findByText(/ARCREEL_DATA_DIR/)).toBeVisible();
  expect(screen.getByRole("button", { name: "更改目录" })).toBeDisabled();
});
