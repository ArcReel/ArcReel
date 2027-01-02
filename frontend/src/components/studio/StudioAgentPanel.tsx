import { Suspense, type CSSProperties } from "react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { useWindowChrome } from "@/desktop/host";
import { LoadingState } from "@/components/shared/LoadingState";
import { MobileSheet } from "./mobile/MobileSheet";
import { useStudio } from "./studio-context";
import { AgentPanelContent } from "./studio-stage-chunks";

export function StudioAgentPanel({ drawer = false }: { drawer?: boolean }) {
  const chrome = useWindowChrome();
  const { t } = useTranslation("dashboard");
  const { location, layout, closeAgent } = useStudio();
  const content = (
    <div className="flex min-h-0 flex-1 flex-col">
      <Suspense fallback={<LoadingState variant="pane" />}>
        <AgentPanelContent />
      </Suspense>
    </div>
  );
  if (layout.mode === "mobile") {
    return (
      <MobileSheet side="bottom" height="full" open={location.session !== null}
        onOpenChange={next => { if (!next) closeAgent(); }} aria-label={t("studio_agent_panel")} data-testid="studio-agent">
        <section className="@container/agent flex min-h-0 w-full min-w-0 flex-1 flex-col">{content}</section>
      </MobileSheet>
    );
  }
  const drawerVars = drawer
    ? ({ "--studio-drawer-left": `${layout.sidebarPx + 2 * layout.gap}px`, "--studio-drawer-w": `${layout.agentDrawerPx}px` } as CSSProperties)
    : undefined;

  return (
    <aside
      aria-label={t("studio_agent_panel")}
      data-testid="studio-agent"
      data-studio-drawer={drawer ? "agent" : undefined}
      data-overlay={drawer ? "true" : undefined}
      style={drawerVars}
      className={cn(
        "surface-island @container/agent flex min-h-0 min-w-0 flex-col overflow-hidden",
        drawer && `absolute left-(--studio-drawer-left) z-sticky w-(--studio-drawer-w) ${chrome ? "top-[50px] bottom-(--studio-gap)" : "inset-y-(--studio-gap)"}`,
      )}
    >
      {content}
    </aside>
  );
}
