import { useEffect } from "react";
import { useTranslation } from "react-i18next";
import { useLocation } from "wouter";
import { settingsSectionPath } from "@/app-routes";
import { useAuthStore } from "@/stores/auth-store";
import { useAppStore } from "@/stores/app-store";
import { onFileDownloaded } from "@/utils/download";
import { useDesktopHost, useDesktopUpdateState } from "./host";

export function DesktopWindowBridge() {
  const desktop = useDesktopHost();
  const { t } = useTranslation("dashboard");
  const [, navigate] = useLocation();
  useEffect(() => {
    if (desktop?.mode !== "remote" || !desktop.window.setRemoteSession) return;
    const sync = ({ isAuthenticated, token }: ReturnType<typeof useAuthStore.getState>) => {
      void desktop.window.setRemoteSession?.(isAuthenticated, token);
    };
    sync(useAuthStore.getState());
    return useAuthStore.subscribe(sync);
  }, [desktop]);
  useEffect(() => desktop?.window.onNavigateRequest(path => navigate(path)), [desktop, navigate]);
  useEffect(() => onFileDownloaded((path, reveal) => {
    useAppStore.getState().pushToast(path, "success", {
      action: { label: t(desktop?.os === "darwin" ? "desktop_finder" : "desktop_explorer"), onClick: reveal },
    });
  }), [desktop, t]);
  return desktop?.capabilities.windowChrome ? <span data-desktop-chrome="1" hidden /> : null;
}

export function DesktopDragStrip() {
  const desktop = useDesktopHost();
  return desktop?.capabilities.windowChrome
    ? <div aria-hidden data-desktop-drag className="fixed inset-x-0 top-0 z-50 h-[50px]" />
    : null;
}

export function DesktopUpdatePill() {
  const desktop = useDesktopHost();
  const { t } = useTranslation("dashboard");
  const [, navigate] = useLocation();
  const update = useDesktopUpdateState();
  if (!desktop?.capabilities.appUpdater || (update.status !== "ready" && update.status !== "available")) return null;
  return (
    <button type="button" data-testid="desktop-update" onClick={() => navigate(settingsSectionPath("about"))}
      className="h-7 min-w-0 truncate rounded-full bg-primary/10 px-3 text-xs font-medium text-foreground hover:bg-primary/20">
      {t(update.status === "ready" ? "desktop_ready" : "about_update_available")} · {update.version}
    </button>
  );
}
