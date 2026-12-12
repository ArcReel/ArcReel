import { useCallback, type CSSProperties } from "react";
import { useTranslation } from "react-i18next";
import { X } from "lucide-react";
import { cn } from "cn";
import { Button } from "@/components/ui/button";
import { useAssistantStore } from "@/stores/assistant-store";
import { useStudio } from "./studio-context";
import { useCloseOnEscape } from "./StudioStage";

/**
 * Agent 面板挂载位（F2 #4501 在此落地会话面板）。占列时宽度来自列宽方案；视口 < 1180 时覆盖在侧栏右侧。
 * 面板从侧栏或定位目标打开，关闭时清除会话和审批，焦点回到原会话行。
 */
export function StudioAgentPanel({ drawer = false }: { drawer?: boolean }) {
  const { t } = useTranslation("dashboard");
  const { location, layout, go } = useStudio();
  const session = useAssistantStore((s) => s.sessions.find((entry) => entry.id === location.session) ?? null);
  const close = useCallback(() => {
    go({ ...location, session: null, approvalId: null });
    const row = document.querySelector<HTMLElement>(`[data-session-id="${CSS.escape(location.session ?? "")}"]`);
    row?.focus({ preventScroll: true });
  }, [go, location]);
  useCloseOnEscape(drawer, close);
  const name = session?.title || t("studio_session_untitled");
  const drawerVars = drawer
    ? ({ "--studio-drawer-left": `${layout.sidebarPx + 2 * layout.gap}px`, "--studio-drawer-w": `${layout.agentDrawerPx}px` } as CSSProperties)
    : undefined;

  return (
    <aside
      aria-label={t("studio_agent_panel")}
      data-testid="studio-agent"
      data-overlay={drawer ? "true" : undefined}
      style={drawerVars}
      className={cn(
        "glass-surface flex min-h-0 min-w-0 flex-col overflow-hidden rounded-xl",
        drawer && "absolute inset-y-(--studio-gap) left-(--studio-drawer-left) z-sticky w-(--studio-drawer-w)",
      )}
    >
      <div className="flex h-12 shrink-0 items-center gap-1 px-3">
        <h2 className="min-w-0 flex-1 truncate text-sm font-semibold" title={name}>
          {name}
        </h2>
        <Button variant="ghost" size="icon-sm" aria-label={t("studio_agent_close")} title={t("studio_agent_close")} onClick={close}>
          <X aria-hidden />
        </Button>
      </div>
      <div className="min-h-0 flex-1 relative overflow-y-auto px-3 pb-3">
        <p className="text-sm text-muted-foreground">{t("studio_mount_pending", { name: t("studio_agent_panel") })}</p>
      </div>
    </aside>
  );
}
