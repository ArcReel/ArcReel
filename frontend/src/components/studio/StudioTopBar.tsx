import { useRef, useState } from "react";
import { episodesApi } from "@/api/episodes";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { useAppStore } from "@/stores/app-store";
import { errMsg } from "@/utils/async";
import { SegmentedControl } from "@/components/ui/segmented-control";
import type { ArtifactCount, EpisodeMeta, ProjectData } from "@/types/project";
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
 * 单行玻璃顶栏：当前集、四阶段切换与「下一步」位置。
 * 「下一步」位置在有返回点时由「返回原处」占用（同一位置、同一时间只放一个去向）。
 * 检查器收成抽屉且未打开时，这里给出唯一的打开入口；抽屉打开后由检查器自身的关闭按钮收回。
 */
export function StudioTopBar() {
  const { t } = useTranslation("dashboard");
  const { location, layout, go, openNotification, canReturn, returnToOrigin, dismissReturn } = useStudio();
  const project = useStudioProject();
  const episodes = project?.episodes ?? NO_EPISODES;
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
      className="glass-surface sg-topbar z-sticky flex h-[52px] shrink-0 items-center gap-3 rounded-[1.125rem] pr-2 pl-4"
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
              const { done, meta } = stageIndicator(stage, project, episode);
              return {
                value: stage,
                label: t(`studio_stage_${stage}`),
                badge: <span aria-hidden className={cn("grid size-[1.43rem] shrink-0 place-items-center rounded-full text-xs font-bold leading-none tabular-nums",
                  current ? "bg-primary text-primary-foreground" : done ? "bg-(--sg-ok-soft) text-good" : "bg-card/60 text-muted-foreground")}>
                  {done ? <Check className="size-3.5" /> : index + 1}
                </span>,
                meta: !current ? meta : null,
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

function isCountDone(count?: ArtifactCount): boolean {
  return Boolean(count && count.total > 0 && count.available === count.total && !count.stale);
}

function formatCount(count?: ArtifactCount): string | null {
  return count?.total ? `${count.available}/${count.total}` : null;
}

function stageIndicator(
  stage: typeof STUDIO_STAGES[number],
  project: ProjectData | null,
  episode?: EpisodeMeta,
): { done: boolean; meta: string | null } {
  if (stage === "assets") {
    const sum = Object.values(project?.status?.assets ?? {}).reduce<ArtifactCount>((acc, item) => ({
      total: acc.total + item.total, available: acc.available + item.available,
      stale: (acc.stale ?? 0) + (item.stale ?? 0),
    }), { total: 0, available: 0 });
    return { done: isCountDone(sum), meta: formatCount(sum) };
  }
  if (!episode) return { done: false, meta: null };
  if (stage === "script") {
    return { done: episode.script_status === "generated" && !episode.needs_replan, meta: null };
  }
  if (stage === "shots") {
    if (episode.storyboards?.total) {
      const display = episode.storyboards.available < episode.storyboards.total || !episode.videos?.total
        ? episode.storyboards
        : episode.videos;
      return {
        done: isCountDone(episode.storyboards) && isCountDone(episode.videos),
        meta: formatCount(display),
      };
    }
    return { done: isCountDone(episode.videos), meta: formatCount(episode.videos) };
  }
  const done = episode.status === "completed";
  return { done, meta: done ? null : formatCount(episode.videos) };
}

function EpisodeTitle({ episode, heading }: { episode: EpisodeMeta; heading: string }) {
  const { location } = useStudio();
  const { t } = useTranslation("dashboard");
  const [draft, setDraft] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const restoreFocusOnCommit = useRef(false);
  const label = t("studio_edit_title");

  function focusTriggerIfIdle() {
    requestAnimationFrame(() => {
      const btn = trigger.current;
      if (!btn || !btn.isConnected || btn.disabled) return;
      if (document.activeElement === document.body || document.activeElement === null) {
        btn.focus();
      }
    });
  }

  async function save() {
    if (draft === null || saving) return;
    const shouldRestoreFocus = restoreFocusOnCommit.current;
    restoreFocusOnCommit.current = false;
    const title = draft.trim();
    setDraft(null);
    if (title === episode.title) {
      if (shouldRestoreFocus) focusTriggerIfIdle();
      return;
    }
    setSaving(true);
    let reopened = false;
    try {
      await episodesApi.updateEpisodeTitle(location.project, episode.episode, title);
      if (useProjectsStore.getState().currentProjectName === location.project) {
        await refreshAfterWrite(location.project, t, { scope: { episodes: [episode.episode] } });
      }
    } catch (error) {
      useAppStore.getState().pushToast(t("episode_title_update_failed", { message: errMsg(error) }), "error");
      reopened = true;
      setDraft(title);
    } finally {
      setSaving(false);
      if (shouldRestoreFocus && !reopened) focusTriggerIfIdle();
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
          restoreFocusOnCommit.current = false;
          setDraft(null);
          requestAnimationFrame(() => trigger.current?.focus());
        }
      }} />
  );
}
