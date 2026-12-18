import { useEffect, useState } from "react";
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

export function useDesktopChromeInsets() {
  const host = useDesktopHost();
  const overlay = host?.os === "win32" ? (navigator as Navigator & { windowControlsOverlay?: Overlay }).windowControlsOverlay : undefined;
  const [insets, setInsets] = useState(() => host?.window.getChromeInsets() ?? { left: 0, right: 0, height: 0 });
  useEffect(() => {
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
