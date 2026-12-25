import { useEffect, useLayoutEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useLocation } from "wouter";
import { ROUTE_APP_STUDIO } from "@/app-routes";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { useAuthStore } from "@/stores/auth-store";
import { useOnboardingStore } from "@/stores/onboarding-store";

export function OnboardingTour() {
  const [path] = useLocation();
  const authenticated = useAuthStore((s) => s.isAuthenticated);
  const lobby = authenticated && path === ROUTE_APP_STUDIO;
  const seen = useOnboardingStore((s) => s.seen);
  const active = useOnboardingStore((s) => s.active);
  const loadStatus = useOnboardingStore((s) => s.loadStatus);
  const exit = useOnboardingStore((s) => s.exit);
  useEffect(() => {
    if (!lobby || seen !== null) return;
    const controller = new AbortController();
    void loadStatus({ signal: controller.signal });
    return () => controller.abort();
  }, [lobby, loadStatus, seen]);

  // 自动引导只在大厅出现。主动重看留在「关于」，不改写用户的地址或返回位置。
  return authenticated && (active || (lobby && seen === false)) ? <TourSteps onExit={exit} /> : null;
}

function TourSteps({ onExit }: { onExit: (action?: "completed" | "skipped") => void }) {
  const { t } = useTranslation("onboarding");
  const [last, setLast] = useState(false);

  // 引导通过 Portal 挂在应用外。弹窗打开时大厅可能还是 aria-live 加载提示，
  // 在稳定的应用根上隔离背景，避免稍后挂载的控件被读屏或获得焦点。
  useLayoutEffect(() => {
    const root = document.getElementById("app-root");
    if (!root) return;
    const wasInert = root.inert;
    root.inert = true;
    return () => { root.inert = wasInert; };
  }, []);

  return (
    <Dialog open onOpenChange={(open) => { if (!open) onExit("skipped"); }}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{t(last ? "lobby_create_title" : "welcome_title")}</DialogTitle>
          <DialogDescription>{t(last ? "lobby_create_body" : "welcome_body")}</DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button variant="ghost" onClick={last ? () => setLast(false) : () => onExit("skipped")}>{t(last ? "prev" : "skip")}</Button>
          <Button onClick={last ? () => onExit("completed") : () => setLast(true)}>{t(last ? "done" : "next")}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
