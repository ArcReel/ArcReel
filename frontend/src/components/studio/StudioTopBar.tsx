import { useTopBarChrome } from "@/desktop/host";
import { useLayoutEffect, useRef, useState } from "react";
import { episodesApi } from "@/api/episodes";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { useAppStore } from "@/stores/app-store";
import { errMsg } from "@/utils/async";
import { SegmentedControl } from "@/components/ui/segmented-control";
import type { ArtifactCount, EpisodeMeta } from "@/types/project";
import { episodeDisplayName } from "@/utils/episode-display";
import { useTranslation } from "react-i18next";
import { Check, CornerUpLeft, Pencil, PanelRightOpen, X } from "lucide-react";
import { cn } from "cn";
import { MigrationReportDialog } from "./shared/MigrationReportDialog";
import { WorkspaceNotifications } from "./shared/WorkspaceNotifications";
import { Button } from "@/components/ui/button";
import { useProjectsStore } from "@/stores/projects-store";
import { useStudio, useStudioProject } from "./studio-context";
import { STUDIO_STAGES, switchStage } from "./studio-location";
import { StudioNextStep } from "./StudioPendingItems";
import { useStudioStore } from "./studio-store";

const NO_EPISODES: never[] = [];

/**
 * 单行玻璃顶栏：当前集、三阶段切换与「下一步」位置。
 * 「下一步」位置在有返回点时由「返回原处」占用（同一位置、同一时间只放一个去向）。
 * 检查器收成抽屉且未打开时，这里给出唯一的打开入口；抽屉打开后由检查器自身的关闭按钮收回。
 */
export function StudioTopBar() {
  const chrome = useTopBarChrome("studio");
  const { t } = useTranslation("dashboard");
  const { location, layout, go, openNotification, canReturn, returnToOrigin, dismissReturn } = useStudio();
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
  const showInspectorToggle = location.view !== "materials" && layout.inspector === "drawer" && !drawerOpen;
  const inspectorLabel = t(location.view === "source" ? "source_open_overview" : "studio_inspector_open");

  return (
    <header
      data-testid="studio-topbar"
      {...chrome}
      className={cn("sg-topbar z-sticky flex shrink-0 items-center gap-3 pr-2 pl-4", chrome.className)}
    >
      <div className="@container/header flex min-w-0 flex-1 items-center gap-1">
        <div className="min-w-0 flex-1 leading-tight">
          <h2 className="truncate font-semibold">
            {episode && location.view === "workbench" && location.stage === "script"
              ? <EpisodeTitle key={episode.episode} episode={episode} heading={heading} />
              : heading || project?.title || location.project}
          </h2>
          {layout.sidebar === "rail" && heading && <p className="truncate text-xs text-muted-foreground">{project?.title || location.project}</p>}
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
      {location.view === "workbench" && location.episode !== null ? (
        <nav aria-label={t("studio_stages")} className="shrink-0">
          <SegmentedControl navigation label={t("studio_stages")} value={location.stage}
            onChange={(stage) => go(switchStage(location, stage))}
            options={STUDIO_STAGES.map((stage, index) => {
              const current = stage === location.stage;
              const done = stageComplete(stage, episode);
              return {
                value: stage,
                label: t(`studio_stage_${stage}`),
                badge: <span aria-hidden className={cn("grid size-[1.43rem] shrink-0 place-items-center rounded-full text-xs font-bold leading-none tabular-nums",
                  current ? "bg-primary text-primary-foreground" : done ? "bg-(--sg-ok-soft) text-good" : "bg-card/60 text-muted-foreground")}>
                  {done ? <Check className="size-3.5" /> : index + 1}
                </span>,
              };
            })} />
        </nav>
      ) : null}
      <div className="flex min-w-fit flex-1 items-center justify-end gap-1">
        {canReturn ? (
          <span className="flex items-center gap-0.5 rounded-full bg-primary/10 p-0.5" data-testid="studio-return">
            <Button size="sm" className="rounded-full" onClick={returnToOrigin}>
              <CornerUpLeft aria-hidden data-icon="inline-start" />
              {t("studio_return_origin")}
            </Button>
            <Button variant="ghost" size="icon-sm" aria-label={t("studio_return_dismiss")} onClick={dismissReturn}>
              <X aria-hidden />
            </Button>
          </span>
        ) : <StudioNextStep />}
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

function isCountDone(count?: ArtifactCount): boolean {
  return Boolean(count && count.total > 0 && count.available === count.total && !count.stale);
}

function stageComplete(stage: typeof STUDIO_STAGES[number], episode?: EpisodeMeta): boolean {
  if (!episode) return false;
  if (stage === "script") return episode.script_status === "generated" && !episode.needs_replan;
  if (stage === "shots") return isCountDone(episode.videos) && (!episode.storyboards?.total || isCountDone(episode.storyboards));
  return episode.status === "completed";
}

function EpisodeTitle({ episode, heading }: { episode: EpisodeMeta; heading: string }) {
  const { location } = useStudio();
  const { t } = useTranslation("dashboard");
  const [draft, setDraft] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const restoreFocusOnCommit = useRef(false);
  const label = t("studio_edit_title");

  // Enter 后等待输入框卸载、保存完成再归还焦点，避免异步保存跨帧时按钮仍然禁用。
  useLayoutEffect(() => {
    if (draft !== null || saving || !restoreFocusOnCommit.current) return;
    restoreFocusOnCommit.current = false;
    if (document.activeElement === document.body || document.activeElement === null) trigger.current?.focus();
  }, [draft, saving]);

  async function save() {
    if (draft === null || saving) return;
    const title = draft.trim();
    setDraft(null);
    if (title === episode.title) return;
    setSaving(true);
    try {
      await episodesApi.updateEpisodeTitle(location.project, episode.episode, title);
      if (useProjectsStore.getState().currentProjectName === location.project) {
        await refreshAfterWrite(location.project, t, { scope: { episodes: [episode.episode] } });
      }
    } catch (error) {
      useAppStore.getState().pushToast(t("episode_title_update_failed", { message: errMsg(error) }), "error");
      restoreFocusOnCommit.current = false;
      setDraft(title);
    } finally {
      setSaving(false);
    }
  }

  return draft === null ? (
    <button type="button" ref={trigger} aria-label={label} title={heading} disabled={saving}
      className="group flex max-w-full items-center gap-1 rounded-md text-left hover:text-primary focus-visible:ring-2 focus-visible:ring-ring"
      onClick={() => setDraft(episode.title)}>
      <span className="truncate">{heading}</span>
      <Pencil aria-hidden className="size-3.5 shrink-0 text-muted-foreground opacity-50 group-hover:opacity-100" />
    </button>
  ) : (
    <input aria-label={label} value={draft} className="w-full rounded-lg bg-card px-2 py-1 ring-2 ring-primary"
      ref={(input) => { if (input && document.activeElement !== input) { input.focus(); input.select(); } }}
      onChange={(event) => setDraft(event.target.value)}
      onBlur={() => void save()}
      onKeyDown={(event) => {
        if (event.nativeEvent.isComposing) return;
        if (event.key === "Enter") {
          restoreFocusOnCommit.current = true;
          event.currentTarget.blur();
        }
        if (event.key === "Escape") {
          event.stopPropagation();
          event.preventDefault();
          restoreFocusOnCommit.current = true;
          setDraft(null);
        }
      }} />
  );
}
