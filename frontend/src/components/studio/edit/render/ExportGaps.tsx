import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { estimateTotalText, quotedCostText, memberReceiptText, skipReasonText } from "@/components/shared/generation/generation-text";
import { isResourceBusy, useActiveResourceIds, useTasksStore } from "@/stores/tasks-store";
import type { FocusTarget, GenerationEstimate, GenerationSubmission } from "@/types";
import type { EditTimelineReadout } from "@/types/edit-timeline";
import { useStudio, useStudioProject } from "../../studio-context";
import { useStudioScrollMemory } from "../../studio-store";
import { useBatchReceipt } from "../../useBatchReceipt";
import { NEEDS_VIDEO_MODEL, ShotDurationConfirmation, ShotEstimateFailure, useShotEstimate } from "../../shots/ShotEstimate";
import { isDirty, isShotDraftPending, shotDraftKey, useShotDrafts } from "../../shots/shot-draft";

import { missingShots } from "./edit-render-model";

type Submission = { result: GenerationSubmission; estimate: GenerationEstimate };

export function ExportGaps({ view, close, disabled, checkSelection }: {
  view: EditTimelineReadout; close: () => void; disabled: boolean; checkSelection: () => Promise<boolean>;
}) {
  const [checking, setChecking] = useState(false);
  const { t } = useTranslation("dashboard");
  const { location, openNotification, go } = useStudio();
  const project = location.project;
  const { timeline: { id, episode }, revision, clips } = view;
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
  const reasons = new Map(estimate?.skipped.map((row) => [row.unit_id, row.reason]));
  const batch = receipt?.result.generation_batch;
  for (const row of batch?.skipped ?? []) reasons.set(row.unit_id, row.reason ?? "reuse");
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
        ...generation_batch.skipped.map((row) => row.unit_id + " · " + skipReasonText(row.reason ?? "reuse")),
      ].join("\n"),
      target: { kind: "shot", episode_id: episode, shot_id: unit_ids[0] },
    }));
  };
  const quotes = new Map(estimate?.targets.map((item) => [item.unit_id, item]));
  for (const item of estimate?.skipped ?? []) {
    if (item.request_duration_seconds) quotes.set(item.unit_id, item);
  }
  const needsModel = [...reasons.values()].some((reason) => NEEDS_VIDEO_MODEL.has(reason));
  return (
    <section className="space-y-2 border-t pt-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <strong role="status">{batch
          ? t("shots_batch_receipt", { count: targets.size, tasks: batch.members.filter((m) => m.receipt === "submitted" && m.task_id).length })
          : state?.status === "loading" ? t("agent_approval_estimate_loading")
          : t("export_gaps", { missing: rows.length, shots: missingShots(rows).length, ready: targets.size })}</strong>
        {receipt ? <Button size="sm" variant="outline" onClick={clear}>{t("common:refresh")}</Button>
          : selection && <Button size="sm" onClick={() => void generate()} disabled={!targets.size || disabled || checking || busy || occupied}>
            {targets.size ? t("export_generate", { shots: targets.size, price: estimateTotalText(state) }) : t("shots_video_new")}
          </Button>}
      </div>
      {state?.status === "failed" && <ShotEstimateFailure failure={state} />}
      {tiers && <ShotDurationConfirmation tiers={tiers} />}
      {needsModel && <Button size="sm" variant="outline" onClick={() => {
        close();
        go({ ...location, view: "settings", settingsTab: "models" });
      }}>{t("shots_needs_video_model")} · {t("shots_configure_model")}</Button>}
      {!!quotes.size && <ul className="divide-y rounded-lg bg-muted/60 px-3">
        {[...quotes].map(([unit, quote]) => <li key={unit} className="flex justify-between gap-2 py-1.5 text-xs">
          <span>{unit}</span><span className="tabular-nums">{quotedCostText(quote)}</span>
        </li>)}
      </ul>}
      <ul ref={scroll} className="relative max-h-56 divide-y overflow-y-auto">
        {rows.map((clip) => {
          const unit = clip.unit_id;
          const member = gaps.get(clip.id)?.reason === "video_missing" ? members.get(unit) : undefined;
          const task = member?.task_id ? tasks.get(member.task_id) : null;
          const seconds = gaps.get(clip.id)?.request_duration_seconds;
          const reason = unsaved.has(unit) ? "unsaved" : reasons.get(unit);
          const detail = task?.status === "failed" ? task.error_message || t("edit_render_task_failed_unknown")
            : task?.status === "cancelled" ? t("edit_render_task_cancelled")
            : task?.status === "succeeded" ? t("tool_task_status_completed")
            : member ? memberReceiptText(member)
            : clip.status !== "video_missing" && clip.status !== "ready"
              ? t(`edit_view_issue_${clip.status}`, { clip: clip.id, missing: clip.missing })
            : reason ? skipReasonText(reason) : batch ? t("assets:sheet_not_submitted")
            : targets.has(unit) ? t("shots_video_new") : t("edit_view_video_missing_note");
          return <li key={clip.id} className="flex items-center gap-2 py-2">
            <Button size="sm" variant="outline" onClick={() => locate({ kind: "clip", episode_id: episode, timeline_id: id, clip_id: clip.id })}>
              {clip.id} · {clip.start}s
            </Button>
            <span className="min-w-0 flex-1 text-xs wrap-anywhere">
              {detail}
              {seconds && clip.trim && seconds < clip.trim.source_out && <span className="block text-warn">
                {t("export_short", { seconds, end: clip.trim.source_out })}
              </span>}
            </span>
            <Button size="sm" variant="link" disabled={clip.status === "unit_deleted"}
              onClick={() => locate({ kind: "shot", shot_id: unit, episode_id: episode })}>{unit}</Button>
          </li>;
        })}
      </ul>
    </section>
  );
}
