import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { ListChecks } from "lucide-react";
import { useLocation } from "wouter";
import { API } from "@/api";
import {
  enqueueAdScript,
  enqueuePromptAuthoring,
  promptAuthoringResourceId,
} from "@/actions/generation";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Popover,
  PopoverContent,
  PopoverDescription,
  PopoverHeader,
  PopoverTitle,
  PopoverTrigger,
} from "@/components/ui/popover";
import { AssetSheetBatchDialog } from "@/components/canvas/lorebook/AssetSheetBatchDialog";
import { StoryboardBatchDialog } from "@/components/canvas/timeline/StoryboardBatchDialog";
import { createScriptEditTimeline } from "@/components/canvas/edit-render/create-script-timeline";
import { refreshAfterWrite } from "@/components/canvas/shared/refreshAfterWrite";
import { promptAuthoringHandoffText } from "@/components/canvas/shared/prompt-authoring-handoff";
import { prefillAssistant } from "@/components/shared/prefill-assistant";
import { useEpisodeLedger } from "@/hooks/useEpisodeLedger";
import { useDebouncedValue } from "@/hooks/useDebouncedValue";
import { useAdScriptStore } from "@/stores/ad-script-store";
import { useAppStore } from "@/stores/app-store";
import { useEpisodeSurfaceStore } from "@/stores/episode-surface-store";
import { episodeScriptRevisionKey, useProjectsStore } from "@/stores/projects-store";
import { useScriptPlanStore } from "@/stores/script-plan-store";
import { isResourceBusy, selectWorkflowEpisodeTaskSignal, useTasksStore } from "@/stores/tasks-store";
import { useWorkflowStore } from "@/stores/workflow-store";
import type { ProjectData, StoryboardBatchKind } from "@/types";
import type { EpisodeEditOverview } from "@/types/edit-timeline";
import type { WorkflowPlan } from "@/types/workflow";
import { errMsg } from "@/utils/async";
import { episodeAgentRef, episodeItemAgentRef, itemPositionLabel } from "@/utils/episode-display";
import { episodeItemKind, findEpisodeItem } from "@/utils/episode-item";
import {
  WORKSPACE_ROUTE_CHARACTERS,
  WORKSPACE_ROUTE_PRODUCTS,
  WORKSPACE_ROUTE_PROPS,
  WORKSPACE_ROUTE_SCENES,
} from "@/app-routes";
import { ProblemList } from "./ProblemList";
import { StepListRow } from "./StepListRow";
import { blockerViews, nextStepForAction } from "./problem-views";
import { buildStepList, type StepAct } from "./step-list";

const PLAN_REFRESH_DEBOUNCE_MS = 250;

const ASSET_ROUTES: [keyof ProjectData, string][] = [
  ["characters", WORKSPACE_ROUTE_CHARACTERS],
  ["scenes", WORKSPACE_ROUTE_SCENES],
  ["props", WORKSPACE_ROUTE_PROPS],
  ["products", WORKSPACE_ROUTE_PRODUCTS],
];

function assetRouteIn(project: ProjectData | null, name: string): string | null {
  if (!project) return null;
  const owner = name.split("/", 1)[0];
  for (const [bucket, route] of ASSET_ROUTES) {
    const table = project[bucket];
    if (table && typeof table === "object" && owner in table) return `/${route}`;
  }
  return null;
}

function addAssetAliases(set: Set<string>, raw: string): void {
  const trimmed = raw.trim();
  if (!trimmed) return;
  set.add(trimmed);
  const slash = trimmed.indexOf("/");
  if (slash > 0) {
    const rest = trimmed.slice(slash + 1);
    if (rest) set.add(rest);
    const secondSlash = rest.indexOf("/");
    if (secondSlash > 0) set.add(rest.slice(0, secondSlash));
  }
}

function extractReferencedAssets(plan: WorkflowPlan | null): ReadonlySet<string> | null {
  if (!plan) return null;
  const sheets = plan.status.artifacts.asset_sheets;
  const content = plan.status.content;
  const hasExplicitSheetReport = sheets !== undefined;
  const contentLists = content
    ? [
        ...content.referenced_assets_without_sheet,
        ...content.referenced_asset_sheets_stale,
        ...content.referenced_assets_without_description,
      ]
    : [];
  if (!hasExplicitSheetReport && contentLists.length === 0) return null;
  const names = new Set<string>();
  for (const name of contentLists) addAssetAliases(names, name);
  for (const collection of Object.values(sheets ?? {})) {
    for (const id of [...(collection.current_ids ?? []), ...(collection.stale_ids ?? []), ...(collection.missing_ids ?? [])]) {
      addAssetAliases(names, id);
    }
  }
  return names;
}

function isDocumentHidden(): boolean {
  return typeof document !== "undefined" && document.visibilityState === "hidden";
}

function useEditOverview(projectName: string, episodeId: number | null, refetchOn: unknown, timelineCount: number) {
  const [overview, setOverview] = useState<{ key: string; value: EpisodeEditOverview } | null>(null);
  const key = `${projectName}::${episodeId ?? ""}`;
  useEffect(() => {
    if (episodeId == null || timelineCount === 0) return;
    const controller = new AbortController();
    API.getEpisodeEditOverview(projectName, episodeId, { signal: controller.signal })
      .then((value) => setOverview({ key, value }))
      .catch(() => {
        if (!controller.signal.aborted) setOverview(null);
      });
    return () => controller.abort();
  }, [projectName, episodeId, refetchOn, timelineCount, key]);
  return timelineCount > 0 && overview?.key === key ? overview.value : null;
}

const CLOSES_POPOVER = new Set<StepAct["intent"]["type"]>([
  "agent",
  "open_author_prompts",
  "open_script_plan",
  "open_ad_script",
  "asset_batch",
  "storyboard_batch",
  "show_surface",
  "view_unit",
  "route",
]);

interface Props {
  projectName: string;
  episode: number | null;
  onViewUnit?: (unitId: string) => void;
  onRegenerate?: (stepId: string, unitIds: string[]) => void;
  onAuthorPrompts?: () => void;
}

export function WorkflowPanel({ projectName, episode, onViewUnit, onRegenerate, onAuthorPrompts }: Props) {
  const { t, i18n } = useTranslation(["workflow", "dashboard", "assets"]);
  const alertId = useId();
  const [, setLocation] = useLocation();
  const [open, setOpen] = useState(false);
  const [assetBatchEpisode, setAssetBatchEpisode] = useState<number | null>(null);
  const [storyboardBatch, setStoryboardBatch] = useState<{ episodeId: number; kind: StoryboardBatchKind } | null>(
    null,
  );
  const [instructionDraft, setInstructionDraft] = useState<{ key: string; value: string } | null>(null);
  const [running, setRunning] = useState(false);

  const plan = useWorkflowStore((s) => s.plan);
  const planKey = useWorkflowStore((s) => s.planKey);
  const loading = useWorkflowStore((s) => s.loading);
  const error = useWorkflowStore((s) => s.error);
  const confirmDurations = useWorkflowStore((s) => s.confirmDurations);
  const confirmedDurations = useWorkflowStore((s) => s.confirmedDurations);
  const refreshPlan = useWorkflowStore((s) => s.refreshPlan);
  const resetTarget = useWorkflowStore((s) => s.resetTarget);
  const projectData = useProjectsStore((s) => s.currentProjectData);
  const scripts = useProjectsStore((s) => s.currentScripts);
  const ledger = useEpisodeLedger();

  const currentKey = `${projectName}::${episode ?? ""}`;
  const shown = planKey === currentKey ? plan : null;
  const episodeId = shown?.status.target?.episode ?? episode;
  const episodeMeta = projectData?.episodes?.find((entry) => entry.episode === episodeId);
  const referencedAssets = useMemo(() => extractReferencedAssets(shown), [shown]);

  const workspaceRevision = useProjectsStore((s) =>
    episode != null
      ? (s.projectWideRevisions[projectName] ?? 0) +
        (s.episodeRevisions[episodeScriptRevisionKey(projectName, episode)] ?? 0)
      : (s.projectSnapshotRevisions[projectName] ?? 0),
  );
  const taskSignal = useTasksStore((s) =>
    selectWorkflowEpisodeTaskSignal(s, projectName, episode, {
      referencedAssets,
      scriptFile: episodeMeta?.script_file ?? null,
    }),
  );
  const liveSignal = `${workspaceRevision}::${taskSignal}`;
  const settledLiveSignal = useDebouncedValue(liveSignal, PLAN_REFRESH_DEBOUNCE_MS);
  const liveSignalRef = useRef(liveSignal);
  useEffect(() => {
    liveSignalRef.current = liveSignal;
  }, [liveSignal]);

  const lastRequestedRef = useRef<{
    key: string;
    signal: string;
    confirmedDurations: Record<string, number>;
  } | null>(null);
  const pendingVisibleRefreshRef = useRef(false);

  useEffect(() => {
    if (!projectName) return;
    if (isDocumentHidden()) {
      pendingVisibleRefreshRef.current = true;
      return;
    }
    pendingVisibleRefreshRef.current = false;
    lastRequestedRef.current = {
      key: currentKey,
      signal: liveSignalRef.current,
      confirmedDurations,
    };
    void refreshPlan(projectName, episode);
  }, [projectName, episode, currentKey, confirmedDurations, refreshPlan]);

  useEffect(() => {
    if (!projectName) return;
    const prev = lastRequestedRef.current;
    if (liveSignalRef.current !== settledLiveSignal || (prev?.key === currentKey && prev.signal === settledLiveSignal)) return;
    if (isDocumentHidden()) {
      pendingVisibleRefreshRef.current = true;
      return;
    }
    pendingVisibleRefreshRef.current = false;
    lastRequestedRef.current = {
      key: currentKey,
      signal: settledLiveSignal,
      confirmedDurations,
    };
    void refreshPlan(projectName, episode);
  }, [projectName, episode, currentKey, settledLiveSignal, confirmedDurations, refreshPlan]);

  useEffect(() => {
    if (!projectName || typeof document === "undefined") return;
    const onVisibilityChange = () => {
      if (document.visibilityState !== "visible" || !pendingVisibleRefreshRef.current) return;
      pendingVisibleRefreshRef.current = false;
      lastRequestedRef.current = {
        key: currentKey,
        signal: liveSignalRef.current,
        confirmedDurations,
      };
      void refreshPlan(projectName, episode);
    };
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => document.removeEventListener("visibilitychange", onVisibilityChange);
  }, [projectName, episode, currentKey, confirmedDurations, refreshPlan]);

  useEffect(() => () => resetTarget(), [resetTarget]);

  const episodeRef = episodeId != null ? episodeAgentRef(ledger, episodeId, t) : "";
  const timelineIds = shown?.status.artifacts.edit_timelines?.timeline_ids;
  const editOverview = useEditOverview(projectName, episodeId ?? null, shown, Array.isArray(timelineIds) ? timelineIds.length : 0);

  const view = useMemo(() => {
    if (!shown || episodeId == null) return null;
    return buildStepList(shown, {
      t,
      lang: i18n.language,
      episodeId,
      episodeRef,
      itemLabel: (itemId) =>
        itemPositionLabel(episodeItemKind(itemId), findEpisodeItem(scripts, itemId)?.position ?? null, t),
      itemAgentRef: (itemId) => episodeItemAgentRef(itemId, scripts, t),
      episodeDurationSeconds: episodeMeta?.duration_seconds ?? null,
      adTargetSeconds: projectData?.content_mode === "ad" ? (projectData.target_duration ?? null) : null,
      assetRoute: (name) => assetRouteIn(projectData, name),
      savedPromptInstructions: episodeMeta?.prompt_authoring_instructions ?? "",
      canAuthorPrompts: Boolean(onAuthorPrompts),
      canViewUnit: Boolean(onViewUnit),
      editOverview,
    });
  }, [shown, episodeId, episodeRef, scripts, episodeMeta, projectData, t, i18n.language, onAuthorPrompts, onViewUnit, editOverview]);

  const blockers = useMemo(() => (shown ? blockerViews(t, shown.blockers) : []), [shown, t]);
  const issues = useMemo(() => (shown ? blockerViews(t, shown.status.issues) : []), [shown, t]);

  const next = view?.next ?? null;
  const instructionKey = next?.instruction ? `${currentKey}::${next.actionType}` : null;
  const instruction =
    instructionKey && instructionDraft?.key === instructionKey
      ? instructionDraft.value
      : (next?.instruction?.initial ?? "");

  const pushToast = useAppStore((s) => s.pushToast);

  const withInstruction = useCallback(
    (text: string) => {
      const extra = instruction.trim();
      return extra ? `${text}\n${t("workflow:agent_prefill_instructions", { instructions: extra })}` : text;
    },
    [instruction, t],
  );

  const run = useCallback(
    async (act: StepAct) => {
      if (episodeId == null) return;
      const intent = act.intent;
      if (CLOSES_POPOVER.has(intent.type)) setOpen(false);
      switch (intent.type) {
        case "agent":
          prefillAssistant(withInstruction(intent.text));
          return;
        case "open_author_prompts":
          onAuthorPrompts?.();
          return;
        case "open_script_plan":
          useScriptPlanStore.getState().open({ projectName, episode: episodeId, replaces: "formal_script" });
          return;
        case "open_ad_script":
          useAdScriptStore.getState().open({ projectName, episode: episodeId, regenerate: intent.regenerate });
          return;
        case "asset_batch":
          setAssetBatchEpisode(intent.episodeId);
          return;
        case "storyboard_batch":
          setStoryboardBatch({ episodeId: intent.episodeId, kind: intent.kind });
          return;
        case "show_surface":
          useEpisodeSurfaceStore.getState().show({ projectName, episode: episodeId, surface: intent.surface });
          return;
        case "view_unit":
          onViewUnit?.(intent.unitId);
          return;
        case "route":
          setLocation(intent.path);
          return;
        default:
          break;
      }
      setRunning(true);
      try {
        switch (intent.type) {
          case "author_prompts_to_agent": {
            await API.savePromptAuthoringInstructions(projectName, episodeId, instruction.trim());
            const pending = shown?.status.content?.pending_authoring_ids.length ?? 0;
            prefillAssistant(
              promptAuthoringHandoffText(t, {
                episodeRef,
                scopeLabel: t("dashboard:prompt_authoring_scope_pending_prefill", { count: pending }),
                rewrite: false,
                instructions: instruction,
              }),
            );
            break;
          }
          case "author_prompts":
            if (isResourceBusy("text_episode_script", projectName, promptAuthoringResourceId(episodeId))) {
              pushToast(t("dashboard:prompt_authoring_busy"), "error");
              break;
            }
            await enqueuePromptAuthoring(projectName, episodeId, {
              entry_ids: null,
              rewrite: false,
              instructions: instruction.trim() || null,
              overwrite_revision: null,
            });
            break;
          case "generate_ad_script":
            if (isResourceBusy("text_episode_script", projectName, promptAuthoringResourceId(episodeId))) {
              pushToast(t("dashboard:ad_script_busy"), "error");
              break;
            }
            await enqueueAdScript(projectName, episodeId, {
              instructions: instruction.trim() || null,
              regenerate: false,
              overwrite_revision: null,
            });
            break;
          case "create_edit_timeline": {
            const { created, refreshed } = await createScriptEditTimeline(projectName, episodeId, t);
            if (refreshed === "success") {
              pushToast(t("workflow:edit_timeline_created", { name: created.timeline.name }), "success");
            }
            void refreshPlan(projectName, episode);
            break;
          }
          case "start_blank_script":
            await API.startBlankScript(projectName, episodeId);
            await refreshAfterWrite(projectName, t, { scope: { episodes: [episodeId] } });
            void refreshPlan(projectName, episode);
            break;
          default:
            break;
        }
      } catch (err) {
        pushToast(errMsg(err), "error");
      } finally {
        setRunning(false);
      }
    },
    [episodeId, episode, withInstruction, onAuthorPrompts, projectName, onViewUnit, setLocation, instruction, shown, t, episodeRef, pushToast, refreshPlan],
  );

  const viewUnit = useMemo(
    () =>
      onViewUnit
        ? (unitId: string) => {
            setOpen(false);
            onViewUnit(unitId);
          }
        : undefined,
    [onViewUnit],
  );

  const headline = view
    ? view.summary
    : shown
      ? nextStepForAction(t, shown.next_action.type)
      : loading
        ? t("plan_loading")
        : t("plan_unavailable");

  return (
    <>
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger
          data-testid="workflow-panel"
          render={
            <Button
              variant="outline"
              size="sm"
              className="max-w-44 min-w-0 shrink @min-[960px]/canvas:max-w-64 @min-[1160px]/canvas:max-w-[24em]"
            />
          }
        >
          <ListChecks aria-hidden data-icon="inline-start" />
          <span className="shrink-0 font-medium text-foreground">{t("panel_title")}</span>
          <span className="min-w-0 truncate text-muted-foreground">{headline}</span>
          {blockers.length > 0 && (
            <Badge variant="destructive">
              <span aria-hidden>{blockers.length}</span>
              <span className="sr-only">{t("panel_blocker_count", { count: blockers.length })}</span>
            </Badge>
          )}
        </PopoverTrigger>
        <PopoverContent
          align="end"
          collisionAvoidance={{ side: "none" }}
          className="relative w-140 max-h-[min(70dvh,640px,var(--available-height))]"
        >
          <PopoverHeader>
            <PopoverTitle>{t("panel_title")}</PopoverTitle>
            <PopoverDescription>{headline}</PopoverDescription>
          </PopoverHeader>

          {view?.adDuration && (
            <Badge
              variant={view.adDuration.over ? "destructive" : "outline"}
              title={view.adDuration.over ? t("ad_duration_over_hint") : undefined}
              data-over={view.adDuration.over || undefined}
            >
              {view.adDuration.total != null
                ? t("ad_duration", { total: view.adDuration.total, target: view.adDuration.target })
                : t("ad_duration_no_script", { target: view.adDuration.target })}
            </Badge>
          )}

          {error && (
            <p className="text-xs text-muted-foreground" role="status">
              {t("plan_refresh_failed")}
            </p>
          )}

          {blockers.length > 0 && (
            <Alert variant="destructive">
              <AlertTitle id={alertId}>{t("blockers_title", { count: blockers.length })}</AlertTitle>
              <AlertDescription>
                <ProblemList problems={blockers} labelledBy={alertId} className="mt-1" />
              </AlertDescription>
            </Alert>
          )}

          {issues.length > 0 && <ProblemList problems={issues} />}

          {view ? (
            <ol className="flex flex-col">
              {view.rows.map((row) => (
                <StepListRow
                  key={row.key}
                  row={row}
                  next={next?.rowKey === row.key ? next : null}
                  instruction={instruction}
                  onInstructionChange={(value) => instructionKey && setInstructionDraft({ key: instructionKey, value })}
                  onRun={(act) => void run(act)}
                  onViewUnit={viewUnit}
                  onRegenerate={onRegenerate}
                  onConfirmDurations={confirmDurations}
                  busy={loading || running}
                />
              ))}
            </ol>
          ) : (
            !shown && (
              <p className="text-xs text-muted-foreground">
                {loading ? t("plan_loading") : t("plan_unavailable")}
              </p>
            )
          )}
        </PopoverContent>
      </Popover>
      {assetBatchEpisode !== null && (
        <AssetSheetBatchDialog
          projectName={projectName}
          scope={{ episode_id: assetBatchEpisode }}
          onClose={() => setAssetBatchEpisode(null)}
        />
      )}
      {storyboardBatch !== null && (
        <StoryboardBatchDialog
          projectName={projectName}
          episode={storyboardBatch.episodeId}
          kind={storyboardBatch.kind}
          onClose={() => setStoryboardBatch(null)}
        />
      )}
    </>
  );
}
