import { useEffect } from "react";
import { useTranslation } from "react-i18next";
import { useLocation } from "wouter";
import { settingsSectionPath } from "@/app-routes";
import { BRAND } from "@/branding";
import { useAppStore } from "@/stores/app-store";
import { onFileDownloaded } from "@/utils/download";
import { useDesktopChromeInsets, useDesktopHost, useDesktopUpdateState } from "./host";

export function DesktopTitleBar() {
  const desktop = useDesktopHost();
  const { t } = useTranslation("dashboard");
  const [, navigate] = useLocation();
  const update = useDesktopUpdateState();
  const insets = useDesktopChromeInsets();
  useEffect(() => desktop?.window.onNavigateRequest(path => navigate(path)), [desktop, navigate]);
  useEffect(() => onFileDownloaded((path, reveal) => {
    useAppStore.getState().pushToast(path, "success", {
      action: { label: t(desktop?.os === "darwin" ? "desktop_finder" : "desktop_explorer"), onClick: reveal },
    });
  }), [desktop, t]);
  if (!desktop?.capabilities.windowChrome) return null;
  return (
    <header data-desktop-chrome="1"
      className="flex h-[38px] shrink-0 select-none items-center gap-2 bg-(--sg-canvas) text-xs text-foreground [-webkit-app-region:drag]"
      style={{ paddingLeft: insets.left, paddingRight: insets.right }}>
      <img src="/logo-light.svg" alt="" draggable={false} className="ml-3 size-5 dark:hidden" />
      <img src="/logo.svg" alt="" draggable={false} className="ml-3 hidden size-5 dark:block" />
      <span className="font-semibold">{BRAND.name}</span>
      <span className="rounded-full bg-foreground/5 px-2 py-0.5 text-muted-foreground">
        {desktop.mode === "local" ? t("desktop_local") : desktop.target.label}
      </span>
      {"version" in update && (
        <button type="button" onClick={() => navigate(settingsSectionPath("about"))}
          className="ml-auto mr-3 h-7 rounded-full bg-primary/10 px-3 font-medium text-foreground hover:bg-primary/20 [-webkit-app-region:no-drag]">
          {t(update.status === "ready" ? "desktop_ready" : "about_update_available")} · {update.version}
        </button>
      )}
    </header>
  );
}
