import { useTranslation } from "react-i18next";
import { CornerUpLeft, PanelRightOpen, X } from "lucide-react";
import { cn } from "cn";
import { MigrationReportNotice } from "@/components/layout/MigrationReportNotice";
import { WorkspaceNotifications } from "@/components/layout/WorkspaceNotificationsDrawer";
import { Button } from "@/components/ui/button";
import { useProjectsStore } from "@/stores/projects-store";
import { useStudio, useStudioProject } from "./studio-context";
import { STUDIO_STAGES, switchStage } from "./studio-location";
import { StudioNextStep } from "./StudioPendingItems";
import { useStudioStore } from "./studio-store";

const NO_EPISODES: never[] = [];

/**
 * 单行玻璃顶栏：当前集、四阶段切换与「下一步」位置。
 * 「下一步」位置在有返回点时由「返回原处」占用（同一位置、同一时间只放一个去向）。
 * 检查器收成抽屉且未打开时，这里给出唯一的打开入口；抽屉打开后由检查器自身的关闭按钮收回。
 */
export function StudioTopBar() {
  const { t } = useTranslation("dashboard");
  const { location, layout, go, openNotification, canReturn, returnToOrigin, dismissReturn } = useStudio();
  const episodes = useStudioProject()?.episodes ?? NO_EPISODES;
  const report = useProjectsStore((s) => s.currentProjectName === location.project ? s.migrationReport : null);
  const drawerOpen = useStudioStore((s) => s.inspectorDrawerOpen);
  const setDrawerOpen = useStudioStore((s) => s.setInspectorDrawerOpen);
  const episode = episodes.find((entry) => entry.episode === location.episode);
  const heading =
    location.view === "settings"
      ? t("studio_project_settings")
      : episode
        ? episode.title
          ? t("studio_episode_full", { episode: episode.episode, title: episode.title })
          : t("studio_episode_number", { episode: episode.episode })
        : "";
  const showInspectorToggle = location.view === "workbench" && location.stage !== "assets" && layout.inspector === "drawer" && !drawerOpen;

  return (
    <header
      data-testid="studio-topbar"
      className="glass-surface flex h-12 shrink-0 items-center gap-2 rounded-xl px-2"
    >
      <div className="@container/header flex min-w-0 flex-1 items-center gap-1">
        <h2 className="min-w-0 truncate px-1 text-sm font-semibold">{heading}</h2>
        {report && (
          <MigrationReportNotice
            key={`${location.project}:${report.migrated_at}`}
            projectName={location.project}
            report={report}
            episodes={episodes}
          />
        )}
      </div>
      {location.view === "workbench" && location.episode !== null ? (
        <nav aria-label={t("studio_stages")} className="flex shrink-0 items-center gap-0.5 rounded-lg bg-muted/60 p-0.5">
          {STUDIO_STAGES.map((stage) => {
            const current = stage === location.stage;
            return (
              <button
                key={stage}
                data-stage={stage}
                type="button"
                aria-current={current ? "page" : undefined}
                onClick={() => go(switchStage(location, stage))}
                className={cn(
                  "h-8 rounded-md px-3 text-sm font-medium whitespace-nowrap transition-colors outline-none",
                  "focus-visible:ring-3 focus-visible:ring-ring/50",
                  current ? "bg-background text-foreground shadow-sm" : "text-muted-foreground hover:text-foreground",
                )}
              >
                {t(`studio_stage_${stage}`)}
              </button>
            );
          })}
        </nav>
      ) : null}
      <div className="flex flex-1 items-center justify-end gap-1">
        {canReturn ? (
          <span className="flex items-center gap-0.5" data-testid="studio-return">
            <Button size="sm" onClick={returnToOrigin}>
              <CornerUpLeft aria-hidden data-icon="inline-start" />
              {t("studio_return_origin")}
            </Button>
            <Button variant="ghost" size="icon-sm" aria-label={t("studio_return_dismiss")} onClick={dismissReturn}>
              <X aria-hidden />
            </Button>
          </span>
        ) : location.view === "workbench" ? (
          <StudioNextStep />
        ) : null}
        <WorkspaceNotifications
          onNavigate={({ target }) => {
            if (target) openNotification(target);
          }}
        />
        {showInspectorToggle ? (
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label={t("studio_inspector_open")}
            title={t("studio_inspector_open")}
            onClick={() => setDrawerOpen(true)}
          >
            <PanelRightOpen aria-hidden />
          </Button>
        ) : null}
      </div>
    </header>
  );
}
