import { useEffect, useLayoutEffect, useState } from "react";
import type { DesktopHost, DesktopUpdateState } from "../../../desktop/src/shared/desktop-bridge";

declare global {
  interface Window {
    arcreelDesktop?: DesktopHost;
  }
}

export function getDesktopHost(): DesktopHost | null {
  const host = typeof window === "undefined" ? undefined : window.arcreelDesktop;
  return host?.bridgeVersion === 1 ? host : null;
}

// Preload installs a frozen bridge for the lifetime of the document.
export function useDesktopHost() {
  return getDesktopHost();
}

export function useDesktopUpdateState() {
  const host = useDesktopHost();
  const [state, setState] = useState<DesktopUpdateState>({ status: "unavailable" });
  useEffect(() => {
    if (!host?.capabilities.appUpdater) return;
    let initial = true;
    const unsubscribe = host.app.onUpdateState(value => {
      initial = false;
      setState(value);
    });
    void host.app.getUpdateState().then(value => {
      if (initial) setState(value);
    });
    return () => { initial = false; unsubscribe(); };
  }, [host]);
  return state;
}

type Overlay = EventTarget & { getTitlebarAreaRect(): DOMRect };

function useDesktopChromeInsets() {
  const desktop = useDesktopHost();
  const host = desktop?.capabilities.windowChrome ? desktop : null;
  const overlay = host?.os === "win32" ? (navigator as Navigator & { windowControlsOverlay?: Overlay }).windowControlsOverlay : undefined;
  const [insets, setInsets] = useState(() => host?.window.getChromeInsets() ?? { left: 0, right: 0, height: 0 });
  useLayoutEffect(() => {
    if (!overlay || !host) return;
    const measure = () => {
      const rect = overlay.getTitlebarAreaRect();
      setInsets(rect.width > 0 ? {
        left: Math.max(0, rect.x),
        right: Math.max(0, window.innerWidth - rect.x - rect.width),
        height: rect.height > 0 ? rect.height : host.window.getChromeInsets().height,
      } : host.window.getChromeInsets());
    };
    measure();
    overlay.addEventListener("geometrychange", measure);
    window.addEventListener("resize", measure);
    return () => {
      overlay.removeEventListener("geometrychange", measure);
      window.removeEventListener("resize", measure);
    };
  }, [host, overlay]);
  return insets;
}

export function useDesktopChromeTop(): number {
  return useDesktopChromeInsets().height;
}

export function useWindowChrome() {
  const desktop = useDesktopHost();
  return desktop?.capabilities.windowChrome ? desktop.os : null;
}

export function useGlobalShellClass() {
  // Native window coordinates stay in pixels as the root font size changes.
  return useWindowChrome() === null
    ? "surface-canvas flex h-dvh flex-col gap-2 overflow-hidden p-2"
    : "surface-canvas flex h-dvh flex-col gap-0 overflow-hidden px-[8px] pb-[8px] pt-0";
}

export function useTopBarChrome(shell: "global" | "studio") {
  const os = useWindowChrome();
  const insets = useDesktopChromeInsets();
  if (os === null) return { className: "glass-surface h-[52px] rounded-[1.125rem]" };

  const windows = os === "win32";
  const edge = shell === "global" ? "-mx-[8px]" : "col-span-full -mx-(--studio-gap)";
  return {
    "data-desktop-drag": true,
    className: `h-[50px] ${edge}`,
    style: {
      paddingLeft: windows ? 16 : insets.left,
      paddingRight: windows ? Math.max(insets.right, 138) + 16 : 16,
    },
  };
}
