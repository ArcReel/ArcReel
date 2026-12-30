import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { AlertTriangle, ImageOff, Loader2 } from "lucide-react";
import { enqueueGeneration } from "@/actions/generation";
import { useAppStore } from "@/stores/app-store";
import { errMsg } from "@/utils/async";
import { Button } from "@/components/ui/button";
import { type SkipReason, estimateTotalText, quotedCostText, memberReceiptText, shotSkipReasonText, skipReasonText } from "@/components/shared/generation/generation-text";
import { isResourceBusy, useActiveResourceIds, useTasksStore } from "@/stores/tasks-store";
import type { FocusTarget, GenerationEstimate, GenerationSubmission } from "@/types";
import type { EditTimelineReadout } from "@/types/edit-timeline";
import { useStudio, useStudioProject } from "../../studio-context";
import { useStudioScrollMemory, useStudioStore } from "../../studio-store";
import { useBatchReceipt } from "../../useBatchReceipt";
import { NEEDS_VIDEO_MODEL, ShotDurationConfirmation, ShotEstimateFailure, useShotEstimate } from "../../shots/ShotEstimate";
import { isDirty, isShotDraftPending, shotDraftKey, useShotDrafts } from "../../shots/shot-draft";

import { useThumbnails } from "../TrackClipVideo";
import { clipLabel } from "../timeline-format";
import { NarrationSetup, useNarrationSetup } from "../../shots/NarrationAction";
import { shotsViewKey, useEpisodeScript, useEpisodeShotStatus, type ShotsView } from "../../shots/episode-shots";
import { issueUnitIds, missingShots } from "./edit-render-model";

type Submission = { result: GenerationSubmission; estimate: GenerationEstimate };

interface GapProps {
  view: EditTimelineReadout;
  close: () => void;
  disabled: boolean;
  checkSelection: () => Promise<boolean>;
}

export function ExportGaps({ withNarration, ...props }: GapProps & { withNarration: boolean }) {
  // 时间线按片段顺序报告缺口。同一镜号只需合成一次。
  const ids = issueUnitIds(props.view.issues.filter(issue => issue.code === "narration_missing"));
  return <>
    <DraftVideoNotice view={props.view} close={props.close} />
    {withNarration && ids.length > 0 && (
      <NarrationGaps key={JSON.stringify(ids)} {...props} ids={ids} />
    )}
    <VideoGaps {...props} />
  </>;
}

function DraftVideoNotice({ view, close }: { view: EditTimelineReadout; close: () => void }) {
  const { t } = useTranslation("dashboard");
  const { location, go } = useStudio();
  const { episode } = view.timeline;
  const status = useEpisodeShotStatus(location.project, episode, true);
  const draftUnitIds = useMemo(() => {
    const map = status.shots;
    if (!map) return [];
    const seen = new Set<string>();
    const list: string[] = [];
    for (const clip of view.clips) {
      if (!clip.unit_id || seen.has(clip.unit_id)) continue;
      if (map[clip.unit_id]?.current_video_role === "draft") {
        seen.add(clip.unit_id);
        list.push(clip.unit_id);
      }
    }
    return list;
  }, [status.shots, view.clips]);

  if (!draftUnitIds.length) return null;

  const jumpToDraftShots = () => {
    const key = shotsViewKey(episode);
    const store = useStudioStore.getState();
    const current = (store.viewState[key] as ShotsView | undefined) ?? {
      query: "",
      filter: "all" as const,
      grid: false,
      selecting: false,
      picked: [],
      preview: "image" as const,
      viewing: false,
    };
    store.setViewState(key, {
      ...current,
      filter: "draft_video",
      grid: true,
      selecting: false,
      picked: [],
    });
    close();
    go({
      ...location,
      stage: "shots",
      episode,
      selection: { kind: "shot", shot_id: draftUnitIds[0] },
    });
  };

  return (
    <section
      data-testid="export-draft-video-warning"
      role="status"
      className="flex flex-wrap items-center justify-between gap-2.5 rounded-xl border border-warn/25 bg-warn/8 px-3 py-2.5 text-xs"
    >
      <div className="flex min-w-0 flex-1 items-start gap-2">
        <AlertTriangle aria-hidden className="mt-0.5 size-4 shrink-0 text-warn" />
        <p className="min-w-0 leading-relaxed text-foreground/90">
          {t("export_draft_video_warning", { count: draftUnitIds.length })}
        </p>
      </div>
      <Button
        size="xs"
        variant="ghost"
        className="shrink-0 rounded-full border border-warn/30 bg-background/75 px-2.5 text-foreground hover:bg-background"
        onClick={jumpToDraftShots}
      >
        {t("export_draft_video_jump")}
      </Button>
    </section>
  );
}

function NarrationGaps({ view, ids, close, disabled, checkSelection }: GapProps & { ids: string[] }) {
  const { t } = useTranslation("dashboard");
  const { location: { project } } = useStudio();
  const { episode } = view.timeline;
  const setup = useNarrationSetup();
  const [checking, setChecking] = useState(false);
  const active = useActiveResourceIds("tts", project);
  const busy = checking || ids.some(id => active.has(id));
  const dirty = useShotDrafts(s => ids.some(id => {
    const draft = s.drafts[shotDraftKey({ project, episode, id })];
    return isDirty(draft) || isShotDraftPending(draft);
  }));
  const available = !disabled && !dirty && setup === "ready";
  const current = useRef(false);
  useLayoutEffect(() => {
    current.current = available;
    return () => { current.current = false; };
  }, [available]);

  const generate = async () => {
    if (!available || busy) return;
    setChecking(true);
    try {
      if (!await checkSelection() || !current.current || ids.some(id => isResourceBusy("tts", project, id))) return;
      const { generation_batch } = await enqueueGeneration(project, {
        scope: "batch", action: "narration_audio", episode_id: episode, unit_ids: ids, force: false,
      });
      const problems = generation_batch.members.filter(m => !m.task_id || m.receipt === "conflict");
      if (problems.length) {
        const messages = problems.map(m => m.unit_id + " · " + memberReceiptText(m, item => shotSkipReasonText(item, "narration")));
        useAppStore.getState().pushToast(messages.join("\n"), "error");
      }
    } catch (error) {
      useAppStore.getState().pushToast(errMsg(error), "error");
    } finally {
      setChecking(false);
    }
  };
  return (
    <section className="flex flex-wrap items-center justify-between gap-2 border-t pt-3">
      <strong role="status">{t("narration_missing", { count: ids.length })}</strong>
      {setup !== "ready" ? <NarrationSetup mode={setup} surface="export" close={close} disabled={disabled} /> : (
        <Button size="sm" disabled={!available || busy} onClick={() => void generate()}>
          {busy && <Loader2 aria-hidden className="animate-spin" />}
          {busy ? t("narration_generating") : t("narration_fill", { count: ids.length })}
        </Button>
      )}
      {dirty && <p className="w-full text-xs text-muted-foreground">{t("narration_save_first")}</p>}
    </section>
  );
}

function VideoGaps({ view, close, disabled, checkSelection }: GapProps) {
  const [checking, setChecking] = useState(false);
  const { t } = useTranslation("dashboard");
  const { location, openNotification, go } = useStudio();
  const thumbs = useThumbnails();
  const { shots } = useEpisodeScript();
  const project = location.project;
  const { timeline: { id, episode }, revision } = view;
  const clips = useMemo(() => view.clips.filter(clip => clip.unit_id !== null), [view.clips]);
  const resource = useStudioProject()?.generation_mode === "reference_video" ? "reference_video" : "video";
  const key = JSON.stringify([project, id, episode, revision]);
  const { receipt, busy, submit, clear } = useBatchReceipt<Submission>(project, key, episode);
  const drafts = useShotDrafts((s) => s.drafts);
  const unsaved = useMemo(() => new Set(clips.flatMap(({ unit_id }) => {
    const draft = drafts[shotDraftKey({ project, episode, id: unit_id })];
    return isDirty(draft) || isShotDraftPending(draft) ? [unit_id] : [];
  })), [clips, drafts, project, episode]);
  const selection = useMemo(() => {
    const ids = missingShots(clips).filter((unit) => !unsaved.has(unit));
    return ids.length ? { scope: "export", action: "video", timeline_id: id, revision, unit_ids: ids } as const : null;
  }, [clips, id, revision, unsaved]);
  const { request, state, tiers } = useShotEstimate(receipt ? null : selection);
  const estimate = receipt?.estimate ?? (state?.status === "ready" ? state.estimate : null);
  const targets = new Set(estimate?.targets.map((row) => row.unit_id));
  const gaps = new Map(estimate?.gaps?.map((row) => [row.clip_id, row]));
  const reasons = new Map<string, SkipReason>(estimate?.skipped.map((row) => [row.unit_id, row]));
  const batch = receipt?.result.generation_batch;
  for (const row of batch?.skipped ?? []) reasons.set(row.unit_id, { reason: row.reason ?? "reuse" });
  const members = new Map(batch?.members.map((row) => [row.unit_id, row]));
  const tasks = useTasksStore((s) => s.rowsById);
  const active = useActiveResourceIds(resource, project);
  const occupied = [...targets].some((unit) => active.has(unit));
  const rows = clips.filter((clip) => clip.status !== "ready" || (batch && gaps.has(clip.id)));
  const scroll = useStudioScrollMemory<HTMLUListElement>(estimate || !selection ? key : null);
  const currentEstimate = useRef<GenerationEstimate | null>(null);
  useLayoutEffect(() => {
    currentEstimate.current = estimate;
    return () => { currentEstimate.current = null; };
  }, [estimate]);
  if (!rows.length) return null;

  const locate = (target: FocusTarget) => {
    if (target.kind === "clip" && location.selection?.kind === "clip" && target.clip_id === location.selection.clip_id) close();
    else openNotification(target);
  };
  const generate = async () => {
    if (disabled || checking || request?.scope !== "export" || !estimate || !targets.size || busy || receipt) return;
    const unit_ids = [...targets];
    setChecking(true);
    try {
      if (!await checkSelection() || currentEstimate.current !== estimate) return;
    } finally {
      setChecking(false);
    }
    if (unit_ids.some((unit) => {
      const draft = useShotDrafts.getState().drafts[shotDraftKey({ project, episode, id: unit })];
      return isDirty(draft) || isShotDraftPending(draft) || isResourceBusy(resource, project, unit);
    })) return;
    const durations = request.confirmed_request_durations;
    const confirmed = durations && Object.fromEntries(unit_ids.filter((unit) => durations[unit]).map((unit) => [unit, durations[unit]]));
    void submit({ ...request, unit_ids, confirmed_request_durations: confirmed }, (result) => ({ result, estimate }), ({ result: { generation_batch } }) => ({
      text: [
        ...generation_batch.members.map((m) => m.unit_id + " · " + memberReceiptText(m)),
        ...generation_batch.skipped.map((row) => row.unit_id + " · " + skipReasonText({ reason: row.reason ?? "reuse" })),
      ].join("\n"),
      target: { kind: "shot", episode_id: episode, shot_id: unit_ids[0] },
    }));
  };
  const quotes = new Map(estimate?.targets.map((item) => [item.unit_id, item]));
  for (const item of estimate?.skipped ?? []) {
    if (item.request_duration_seconds) quotes.set(item.unit_id, item);
  }
  const needsModel = !receipt && [...reasons.values()].some(({ reason }) => NEEDS_VIDEO_MODEL.has(reason));
  const missingBoards = new Set(shots.filter((shot) => !shot.reference && !shot.image).map((shot) => shot.id));
  const board = rows.find((clip) => clip.status === "video_missing" && missingBoards.has(clip.unit_id) && !unsaved.has(clip.unit_id));
  const prompt = rows.find((clip) => reasons.get(clip.unit_id)?.reason === "script_prompt_pending");
  const fix = board ?? prompt;
  const configure = () => {
    close();
    go({ ...location, view: "settings", settingsTab: "models" });
  };
  return (
    <section className="space-y-2 border-t pt-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <strong role="status">{batch
          ? t("shots_batch_receipt", { count: targets.size, tasks: batch.members.filter((m) => m.receipt === "submitted" && m.task_id).length })
          : state?.status === "loading" ? t("agent_approval_estimate_loading")
          : t("export_gaps", { missing: rows.length, shots: missingShots(rows).length, ready: targets.size })}</strong>
        {receipt ? <Button size="sm" variant="outline" onClick={clear}>{t("common:refresh")}</Button>
          : targets.size > 0 ? <Button size="sm" onClick={() => void generate()} disabled={disabled || checking || busy || occupied}>
            {t("export_generate", { shots: targets.size, price: estimateTotalText(state) })}
          </Button>
          : needsModel ? <Button size="sm" onClick={configure}>{t("export_configure_model")}</Button>
          : fix && estimate && !tiers ? <Button size="sm"
              onClick={() => locate({ kind: "shot", shot_id: fix.unit_id, episode_id: episode })}>{t(board ? "export_add_board" : "edit_prompt")}</Button>
          : null}
      </div>
      {state?.status === "failed" && <ShotEstimateFailure failure={state} />}
      {tiers && <ShotDurationConfirmation tiers={tiers} />}
      {needsModel && targets.size > 0 && <Button size="sm" variant="outline" onClick={configure}>{t("export_configure_model")}</Button>}
      {!!quotes.size && <ul className="divide-y rounded-lg bg-muted/60 px-3">
        {[...quotes].map(([unit, quote]) => <li key={unit} className="flex justify-between gap-2 py-1.5 text-xs">
          <span>{unit}</span><span className="tabular-nums">{quotedCostText(quote)}</span>
        </li>)}
      </ul>}
      <ul ref={scroll} className="relative max-h-72 divide-y overflow-y-auto">
        {rows.map((clip, index) => {
          const unit = clip.unit_id;
          const label = clipLabel(clip, index);
          const thumbnail = thumbs.get(unit);
          const member = gaps.get(clip.id)?.reason === "video_missing" ? members.get(unit) : undefined;
          const task = member?.task_id ? tasks.get(member.task_id) : null;
          const seconds = gaps.get(clip.id)?.request_duration_seconds;
          const skipped = unsaved.has(unit) ? { reason: "unsaved" } : reasons.get(unit);
          const reason = skipped?.reason;
          const detail = task?.status === "failed" ? task.error_message || t("edit_render_task_failed_unknown")
            : task?.status === "cancelled" ? t("edit_render_task_cancelled")
            : task?.status === "succeeded" ? t("tool_task_status_completed")
            : member ? memberReceiptText(member)
            : clip.status !== "video_missing" && clip.status !== "ready"
              ? clip.status === "video_short" ? t("edit_clip_missing", { seconds: clip.missing }) : t(`edit_clip_status_${clip.status}`)
            : reason && NEEDS_VIDEO_MODEL.has(reason) ? t("shots_needs_video_model")
            : missingBoards.has(unit) && (reason === "generation_unit_input_unusable" || reason === "script_prompt_pending") ? t("export_no_board")
            : skipped ? skipReasonText(skipped) : batch ? t("assets:sheet_not_submitted")
            : targets.has(unit) ? t("edit_clip_status_video_missing") : missingBoards.has(unit) ? t("export_no_board") : t("edit_view_video_missing_note");
          return <li key={clip.id} className="flex items-center gap-3 py-2">
            {thumbnail ? <img src={thumbnail} alt="" className="aspect-video w-16 shrink-0 rounded-md object-cover" /> :
              <span className="edit-strip grid aspect-video w-16 shrink-0 place-items-center rounded-md text-white/70">
                <ImageOff aria-hidden className="size-4" />
              </span>}
            <div className="min-w-0 flex-1 text-xs wrap-anywhere">
              <p className="font-medium text-foreground tabular-nums">{label}</p>
              <p className="text-muted-foreground">{detail}</p>
              {seconds && clip.trim && seconds < clip.trim.source_out && <span className="block text-warn">
                {t("export_short", { seconds, end: clip.trim.source_out })}
              </span>}
            </div>
            <Button size="sm" variant="ghost" aria-label={t("export_locate") + " · " + label}
              onClick={() => locate({ kind: "clip", episode_id: episode, timeline_id: id, clip_id: clip.id })}>
              {t("export_locate")}
            </Button>
          </li>;
        })}
      </ul>
    </section>
  );
}
