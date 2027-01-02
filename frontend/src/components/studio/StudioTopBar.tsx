import { useTopBarChrome } from "@/desktop/host";
import { EditableTitle } from "./shared/EditableTitle";
import { episodesApi } from "@/api/episodes";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { useAppStore } from "@/stores/app-store";
import { errMsg } from "@/utils/async";
import { MobileSidebarTrigger } from "./mobile/MobileStudioDock";
import type { EpisodeMeta } from "@/types/project";
import { episodeDisplayName } from "@/utils/episode-display";
import { useTranslation } from "react-i18next";
import { CornerUpLeft, PanelRightOpen, X } from "lucide-react";
import { cn } from "cn";
import { MigrationReportDialog } from "./shared/MigrationReportDialog";
import { WorkspaceNotifications } from "./shared/WorkspaceNotifications";
import { Button } from "@/components/ui/button";
import { useProjectsStore } from "@/stores/projects-store";
import { useStudio, useStudioProject } from "./studio-context";
import { StudioStageNavigation } from "./StudioStageNavigation";
import { StudioNextStep } from "./StudioPendingItems";
import { warmStudioStage, warmStudioView } from "./studio-stage-chunks";
import { useStudioStore } from "./studio-store";

const NO_EPISODES: never[] = [];

/**
 * 单行玻璃顶栏：当前集、三阶段切换与「下一步」位置。
 * 「下一步」位置在有返回点时由「返回原处」占用（同一位置、同一时间只放一个去向）。
 * 手机上的阶段导航和检查器入口移到底栏，给标题留出空间。
 */
export function StudioTopBar() {
  const chrome = useTopBarChrome("studio");
  const { t } = useTranslation("dashboard");
  const { location, layout, openNotification, canReturn, returnToOrigin, dismissReturn } = useStudio();
  const project = useStudioProject();
  const episodes = project?.episodes ?? NO_EPISODES;
  const report = useProjectsStore((s) => s.currentProjectName === location.project ? s.migrationReport : null);
  const drawerOpen = useStudioStore((s) => s.inspectorDrawerOpen);
  const setDrawerOpen = useStudioStore((s) => s.setInspectorDrawerOpen);
  const episode = episodes.find((entry) => entry.episode === location.episode);
  const heading = location.view === "materials" ? t("studio_materials") : location.view === "assets" ? t("studio_assets") : location.view === "source" ? t("studio_source") :
    location.view === "settings"
      ? t("studio_project_settings")
      : episode
        ? episodeDisplayName(episodes, episode.episode, t, true)
        : "";
  const mobile = layout.mode === "mobile";
  const showInspectorToggle = !mobile && location.view !== "materials" && layout.inspector === "drawer" && !drawerOpen;
  const inspectorLabel = t(location.view === "source" ? "source_open_overview" : "studio_inspector_open");

  return (
    <header
      data-testid="studio-topbar"
      {...(mobile ? {} : chrome)}
      className={mobile ? "sg-topbar z-sticky flex h-12 shrink-0 items-center gap-1.5 px-2" : cn("sg-topbar z-sticky flex shrink-0 items-center gap-3 pr-2 pl-4", chrome.className)}
    >
      {mobile && <MobileSidebarTrigger />}
      <div className="@container/header flex min-w-0 flex-1 items-center gap-1">
        <div className="min-w-0 flex-1 leading-tight">
          <h2 className="truncate font-semibold">
            {episode && location.view === "workbench" && location.stage === "script"
              ? <EpisodeTitle key={episode.episode} episode={episode} heading={heading} />
              : heading || project?.title || location.project}
          </h2>
          {(layout.sidebar === "rail" || (mobile && location.view === "workbench")) && heading && <p className="truncate text-xs text-muted-foreground">{project?.title || location.project}</p>}
        </div>
        {report && (
          <MigrationReportDialog
            key={`${location.project}:${report.migrated_at}`}
            projectName={location.project}
            report={report}
            episodes={episodes}
          />
        )}
      </div>
      {!mobile && location.view === "workbench" && location.episode !== null && <StudioStageNavigation />}
      <div className={cn("flex items-center justify-end gap-1", mobile ? "shrink-0" : "min-w-fit flex-1")}>
        {canReturn ? (
          <span className="flex items-center gap-0.5 rounded-full bg-primary/10 p-0.5" data-testid="studio-return">
            <Button size="sm" className={mobile ? "h-9 rounded-full" : "rounded-full"} aria-label={t("studio_return_origin")} onClick={returnToOrigin}>
              <CornerUpLeft aria-hidden data-icon="inline-start" />
              {mobile ? t("common:back") : t("studio_return_origin")}
            </Button>
            <Button variant="ghost" size="icon-sm" className={mobile ? "size-9" : undefined} aria-label={t("studio_return_dismiss")} onClick={dismissReturn}>
              <X aria-hidden />
            </Button>
          </span>
        ) : <StudioNextStep onPrefetch={(stage) => {
          if (stage === "assets") warmStudioView("assets");
          else warmStudioStage(stage);
        }} />}
        <WorkspaceNotifications
          onNavigate={({ target }) => {
            if (target) openNotification(target);
          }}
        />
        {showInspectorToggle ? (
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label={inspectorLabel}
            title={inspectorLabel}
            onClick={() => setDrawerOpen(true)}
          >
            <PanelRightOpen aria-hidden />
          </Button>
        ) : null}
      </div>
    </header>
  );
}

function EpisodeTitle({ episode, heading }: { episode: EpisodeMeta; heading: string }) {
  const { location } = useStudio();
  const { t } = useTranslation("dashboard");
  async function save(title: string) {
    try {
      await episodesApi.updateEpisodeTitle(location.project, episode.episode, title);
      if (useProjectsStore.getState().currentProjectName === location.project) {
        await refreshAfterWrite(location.project, t, { scope: { episodes: [episode.episode] } });
      }
      return true;
    } catch (error) {
      useAppStore.getState().pushToast(t("episode_title_update_failed", { message: errMsg(error) }), "error");
      return false;
    }
  }

  return <EditableTitle value={episode.title} heading={heading} label={t("studio_edit_title")} onSave={save} />;
}
