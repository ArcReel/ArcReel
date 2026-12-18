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
        left: Math.max(0, rect.x), right: Math.max(0, window.innerWidth - rect.x - rect.width), height: rect.height,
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

export function useWindowChrome() {
  const desktop = useDesktopHost();
  return desktop?.capabilities.windowChrome ? desktop.os : null;
}

export function useGlobalShellClass() {
  const os = useWindowChrome();
  const padding = os === "win32" ? "px-[8px] pb-[8px]" : os === "darwin" ? "p-[8px]" : "p-2";
  return `surface-canvas flex h-dvh flex-col gap-2 overflow-hidden ${padding}`;
}

export function useTopBarChrome(shell: "global" | "studio") {
  const os = useWindowChrome();
  const insets = useDesktopChromeInsets();
  const windows = os === "win32";
  // Extend only the header into the window edges, keeping the body gutters.
  const edge = shell === "global" ? "-mx-[8px]" : "-mt-(--studio-gap) -mr-(--studio-gap)";
  return {
    "data-desktop-drag": os ? true : undefined,
    className: windows
      ? `h-[48px] rounded-none border-b border-border/60 ${edge}`
      : "h-[52px] rounded-[1.125rem]",
    style: windows ? { paddingRight: Math.max(insets.right, 12) }
      : os === "darwin" && shell === "global" ? { paddingLeft: insets.left } : undefined,
  };
}
