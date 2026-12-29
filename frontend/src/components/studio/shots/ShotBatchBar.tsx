import { CandidateCount } from "../shared/CandidateControls";
import { NarrationSetup, narrationText, useNarrationSetup } from "./NarrationAction";
import { useShotsView, type EpisodeScriptRead } from "./episode-shots";
import type { WorkflowAdmission } from "@/types/workflow";
import { formatCurrencyAmount } from "@/utils/providers/cost-format";
import { useMemo, useState } from "react";
import type { TFunction } from "i18next";
import { useTranslation } from "react-i18next";
import { Bot, Sparkles } from "lucide-react";
import { cn } from "cn";
import { Button } from "@/components/ui/button";
import { EpisodeItemRef } from "@/components/shared/episode-item/EpisodeItemRef";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { ShotEstimateFacts, useShotEstimate, ShotDurationConfirmation, ShotEstimateFailure } from "./ShotEstimate";
import { composerDraftKey, useAssistantStore } from "@/stores/assistant-store";
import { useProjectsStore } from "@/stores/projects-store";
import type { GenerationEstimate, GenerationEstimateRequest, GenerationSubmission } from "@/types";
import { type SkipReason, estimateTotalText, memberReceiptText, shotSkipReasonText, quotedCostText } from "@/components/shared/generation/generation-text";
import { useBatchReceipt } from "../useBatchReceipt";
import { NEW_SESSION } from "../agent/useStudioSessionRoute";
import { useStudio, useStudioProject } from "../studio-context";
import { isDirty, isShotDraftPending, shotDraftKey, useShotDrafts } from "./shot-draft";
import { reviewableGrids, useEpisodeGrids } from "./ShotGridSplit";

type BatchAction = "storyboard" | "video" | "narration";

export function ShotBatchBar({ picked: chosen, read }: { picked: string[]; read: EpisodeScriptRead }) {
  const { shots } = read;
  const reference = read.kind === "video_units";
  const { t } = useTranslation("dashboard");
  const { location, openFocus } = useStudio();
  const episode = location.episode!;
  // 有未保存输入的镜头不进估算与提交，避免按旧稿计费；其余镜头照常。
  const unsavedKey = useShotDrafts((s) =>
    chosen.filter((id) => {
      const draft = s.drafts[shotDraftKey({ project: location.project, episode, id })];
      return isDirty(draft) || isShotDraftPending(draft);
    }).join("\n"));
  const unsaved = useMemo(() => (unsavedKey ? unsavedKey.split("\n") : []), [unsavedKey]);
  const picked = useMemo(() => chosen.filter((id) => !unsaved.includes(id)), [chosen, unsaved]);
  const fingerprint = useProjectsStore((s) => s.getAssetFingerprint);
  const project = useStudioProject();
  const supportsGrid = !reference && project?.content_mode !== "ad";
  const grids = useEpisodeGrids();
  const [action, setAction] = useState<BatchAction>(reference ? "video" : "storyboard");
  const narration = action === "narration";
  const setup = useNarrationSetup(narration);
  const needsSetup = narration && setup !== "ready";
  const actions: { value: BatchAction; label: string }[] = [];
  if (!reference) actions.push({ value: "storyboard", label: t("shots_preview_image") });
  actions.push({ value: "video", label: t("shots_preview_video") });
  if (narration || project?.content_mode !== "drama" || project.narration_delivery === "use_tts" ||
      shots.some(shot => narrationText(read.kind, shot.row))) {
    actions.push({ value: "narration", label: t("narration_section") });
  }
  const [count, setCount] = useState(1);
  const [redo, setRedo] = useState(false);
  const [gridSelected, setGrid] = useState(false);
  const grid = action === "storyboard" && supportsGrid && gridSelected;
  // 退场时仍在显示上次勾选，异步回执从退出选择这一刻起交给通知。
  const [{ selecting }] = useShotsView();
  const key = JSON.stringify([selecting, location.project, episode, action, redo, grid, chosen, picked]);
  const { busy, receipt: shown, clear, submit } = useBatchReceipt<ShotReceipt>(location.project, key);
  // 空选不请求：unit_ids 省略即全集，不能作为空选的退化。
  const selection = useMemo<GenerationEstimateRequest | null>(() => {
    if (!picked.length || needsSetup) return null;
    if (action === "narration") return {
      scope: "batch", action: "narration_audio", episode_id: episode, unit_ids: picked, force: redo,
    };
    const base = { scope: "batch", episode_id: episode, unit_ids: picked, force: redo, ...(count > 1 ? { count } : {}) } as const;
    return action === "storyboard"
      ? { ...base, action, ...(grid ? { storyboard_method: "grid" as const } : {}) }
      : { ...base, action };
  }, [action, count, episode, grid, needsSetup, picked, redo]);
  const { request, state, tiers } = useShotEstimate(selection, chosen);
  const priced = state?.status === "ready" ? state.estimate : null;
  const estimate: GenerationEstimate | null = unsaved.length
    ? {
        ...(priced ?? { targets: [], estimated_cost: null, unpriced_count: 0 }),
        skipped: [...unsaved.map((id) => ({ unit_id: id, reason: "unsaved" })), ...(priced?.skipped ?? [])],
      }
    : priced;
  // 逐张会为这些镜头计费，而它们已有可先审阅切分的联合图（切分不另计费）。只提示，不改作者选的方式。
  const splittable = supportsGrid && action === "storyboard" && !grid && priced
    ? priced.targets.map((row) => row.unit_id).filter((id) => {
        const shot = shots.find((item) => item.id === id);
        return !!shot && reviewableGrids(grids ?? [], shot, fingerprint).length > 0;
      })
    : [];
  const counts = estimate && {
    fresh: estimate.targets.filter((row) => row.kind !== "redo").length,
    redone: estimate.targets.filter((row) => row.kind === "redo").length,
    skipped: estimate.skipped.length,
  };

  const generate = () => {
    if (request?.scope !== "batch" || !request.unit_ids || !estimate?.targets.length || (tiers && !tiers.checked)) return;
    // 仅提交本轮报价放行的勾选项。即使其他窗口刚好释放占用，也不能扩大计费范围。
    const ready = new Set(estimate.targets.map((row) => row.unit_id));
    const unit_ids = picked.filter((id) => ready.has(id));
    const batch = { ...request, unit_ids };
    if (batch.action === "video" && batch.confirmed_request_durations) {
      const approved = Object.entries(batch.confirmed_request_durations).filter(([id]) => ready.has(id));
      if (approved.length) batch.confirmed_request_durations = Object.fromEntries(approved);
      else delete batch.confirmed_request_durations;
    }
    void submit(batch, (result) => shotReceipt(result, chosen, estimate.skipped, t, (reason) => shotSkipReasonText(reason, action, grid)), ({ title, rows }) => ({
      text: [`${t("studio_episode_number", { episode })} · ${title}`, ...rows.map(({ id, text }) => `${id} · ${text}`)].join("\n"),
      target: { kind: "shot", episode_id: episode, shot_id: unit_ids[0] },
    })).then(ok => { if (ok) setCount(1); });
  };

  const handoff = () => {
    if (!estimate?.targets.length) return;
    const text = handoffText(estimate, { episode, action, redo, grid }, t);
    const assistant = useAssistantStore.getState();
    const session = location.session && location.session !== NEW_SESSION ? location.session : null;
    const draftKey = composerDraftKey(location.project, session);
    // 新草稿只带本集范围，不附当前画面的单镜引用；已有草稿与其冻结引用原样保留，交接内容追加在末尾。
    if (!assistant.composerDrafts[draftKey]?.text.trim()) assistant.setComposerReference(draftKey, { kind: "episode", episode_id: episode });
    if (!location.session) assistant.setIsDraftSession(true);
    assistant.setInput(text);
    openFocus({ kind: "session", session_id: location.session ?? NEW_SESSION });
  };

  return (
    <div data-testid="shot-batch" className="glass-surface relative flex min-h-0 flex-col overflow-hidden rounded-2xl text-sm">
      <div className="min-h-0 space-y-2 overflow-y-auto p-3 max-md:overscroll-contain max-md:wrap-anywhere max-md:[&_.shot-seg]:max-w-full max-md:[&_.sg-seg-label]:whitespace-normal">
        <div className="flex flex-wrap items-center gap-2">
          {!shown && !narration && <CandidateCount count={count} change={setCount} disabled={busy} />}
          {actions.length > 1 && <SegmentedControl<BatchAction> className="shot-seg" label={t("shots_batch_action")} value={action} onChange={setAction}
            options={actions} />}
          <SegmentedControl className="shot-seg" label={t("shots_batch_mode")} value={redo ? "redo" : "missing"} onChange={(v) => setRedo(v === "redo")}
            options={[{ value: "missing", label: t("shots_batch_missing") }, { value: "redo", label: t("shots_batch_redo") }]} />
          {supportsGrid && action === "storyboard" && <SegmentedControl className="shot-seg" label={t("shots_batch_method")}
            value={grid ? "grid" : "single"} onChange={(v) => setGrid(v === "grid")}
            options={[{ value: "single", label: t("shots_batch_single") }, { value: "grid", label: t("shots_batch_grid") }]} />}
        </div>
        {shown ? <BatchReceipt result={shown} /> : needsSetup ? <NarrationSetup mode={setup} surface="batch" /> : (
          <>
            {tiers && <ShotDurationConfirmation tiers={tiers} />}
            <p data-testid="shot-batch-summary" className="tabular-nums" aria-live="polite">
              {!chosen.length ? t("shots_batch_pick")
                : state?.status === "failed" ? <ShotEstimateFailure failure={state} />
                : state?.status === "loading" ? t("agent_approval_estimate_loading")
                : counts && t("shots_batch_counts", {
                    picked: chosen.length, fresh: counts.fresh, redone: counts.redone, skipped: counts.skipped,
                  })}
            </p>
            {!narration && <ShotEstimateFacts state={state} count={count} />}
            {action === "storyboard" && grid && picked.length > 0 && (
              <p className="text-xs text-muted-foreground">{t("shots_batch_grid_flow")}</p>
            )}
            {splittable.length > 0 && (
              <p data-testid="shot-batch-grid-hint" className="text-xs text-muted-foreground wrap-anywhere">
                {t("shots_batch_grid_hint", { ids: splittable.join(t("shots_id_separator")) })}
              </p>
            )}
            {estimate && estimate.skipped.length > 0 && (
              <details className="text-xs text-muted-foreground">
                <summary className="cursor-pointer">{t("shots_batch_skipped", { count: estimate.skipped.length })}</summary>
                <ul className="relative mt-1 max-h-24 space-y-0.5 overflow-y-auto">
                  {estimate.skipped.map((row) => (
                    <li key={row.unit_id} className="wrap-anywhere"><span className="font-mono">{row.unit_id}</span> · {row.request_duration_seconds
                      ? t("agent_approval_confirm_duration", { seconds: row.request_duration_seconds, cost: quotedCostText(row) })
                      : shotSkipReasonText(row, action, grid)}</li>
                  ))}
                </ul>
              </details>
            )}
          </>
        )}
        <div className="flex flex-wrap items-center justify-end gap-2">
          {shown ? (
            <Button size="sm" variant="outline" onClick={clear}>{t("common:close")}</Button>
          ) : needsSetup ? null : (
            <>
              <Button size="sm" variant="outline" disabled={!estimate?.targets.length || busy || (tiers && !tiers.checked)} onClick={handoff}>
                <Bot aria-hidden />{t("shots_handoff")}
              </Button>
              <Button size="sm" className="h-auto min-h-7 whitespace-normal max-md:max-w-full max-md:flex-wrap" disabled={!estimate?.targets.length || busy || (tiers && !tiers.checked)}
                onClick={generate}>
                <Sparkles aria-hidden />
                <span>{t(narration ? "narration_batch_generate" : redo ? "shots_batch_submit_redo" : "shots_batch_submit",
                  { count: estimate?.targets.length ?? 0 })}</span>
                {!narration && state && state.status !== "failed" && <span className="tabular-nums">{estimateTotalText(state)}</span>}
              </Button>
            </>
          )}
        </div>
      </div>
    </div>
  );
}

type ShotReceipt = ReturnType<typeof shotReceipt>;

function shotReceipt(result: GenerationSubmission, chosen: string[], preview: GenerationEstimate["skipped"], t: TFunction<"dashboard">, reasonText: (item: SkipReason) => string) {
  const { members, skipped } = result.generation_batch;
  // 一张联合图对应多镜：按真实任务号去重计数，复用的已有任务不算本次新建。
  const created = new Set(members.filter((m) => m.receipt === "submitted" && m.task_id).map((m) => m.task_id));
  const blocked = result.batch_admission && result.batch_admission.decision !== "admitted" ? result.batch_admission : null;
  const reasons = new Map<string, SkipReason>(preview.map((row) => [row.unit_id, row]));
  for (const row of skipped) reasons.set(row.unit_id, { reason: "reuse" });
  const submitted = new Map(members.map((member) => [member.unit_id, memberReceiptText(member, reasonText)]));
  const rows = chosen.map((id) => {
    const reason = reasons.get(id);
    return { id, text: submitted.get(id) ?? (reason ? reasonText(reason) : t("assets:sheet_not_submitted")), skipped: !!reason };
  });
  return { title: t("shots_batch_receipt", { tasks: created.size, count: rows.length }), rows, blocked };
}

function BatchReceipt({ result }: { result: ShotReceipt }) {
  return (
    <div data-testid="shot-batch-receipt" className="space-y-1" role="status">
      <p className="font-medium">{result.title}</p>
      {result.blocked && <ShotProblems admission={result.blocked} />}
      <ul className="relative max-h-28 space-y-0.5 overflow-y-auto text-xs">
        {result.rows.map(({ id, text, skipped }) => (
          <li key={id} className={cn("wrap-anywhere", skipped && "text-muted-foreground")}><span className="font-mono">{id}</span> · {text}</li>
        ))}
      </ul>
    </div>
  );
}

function handoffText(
  estimate: GenerationEstimate,
  scope: { episode: number; action: BatchAction; redo: boolean; grid: boolean },
  t: TFunction<"dashboard">,
) {
  const action = t(scope.action === "narration" ? "narration_section" : scope.action === "video" ? "shots_handoff_action_video"
    : scope.grid ? "shots_handoff_action_grid" : "shots_handoff_action_storyboard");
  const mode = t(scope.redo ? "shots_batch_redo" : "shots_batch_missing");
  // 只交接可执行的镜头；没有可执行镜头时按钮不可用。
  const lines = [
    t("shots_handoff_intro", { episode: scope.episode, action, mode }),
    ...(estimate.count_per_target && estimate.count_per_target > 1 ? [t("candidate_count") + " · " + estimate.count_per_target] : []),
    t("shots_handoff_ready", { ids: estimate.targets.map((row) => row.unit_id).join(t("shots_id_separator")) }),
  ];
  if (estimate.skipped.length) {
    lines.push(t("shots_handoff_skipped"));
    for (const row of estimate.skipped) lines.push(t("shots_handoff_skip_item", { id: row.unit_id, reason: shotSkipReasonText(row, scope.action, scope.grid) }));
    lines.push(t("shots_handoff_diagnose"));
  }
  return lines.join("\n");
}

function ShotProblems({ admission }: { admission: WorkflowAdmission }) {
  const { t } = useTranslation("workflow");
  const tiers = admission.confirmation?.tiers ?? [];
  const withheld = admission.units.filter((u) => u.withheld || u.problems.some((p) => p.code === "generation_batch_admission_withheld"));
  return <div className="space-y-1 rounded-xl bg-warn/10 p-2 text-xs wrap-anywhere">
    <p className="font-medium text-warn">{admission.decision === "blocked" ? t("admission_blocked_intro")
      : t("admission_confirm_intro", { count: tiers.reduce((n, tier) => n + tier.unit_count, 0) })}</p>
    {tiers.map((tier) => <p key={tier.request_duration_seconds}>
      {tier.unit_ids.map((id) => <EpisodeItemRef key={id} itemId={id} />)} · {tier.request_duration_seconds == null ? t("tier_unknown") : t("duration_seconds", { value: tier.request_duration_seconds })}
      {" · "}{tier.cost_amount != null && tier.cost_currency ? formatCurrencyAmount(tier.cost_currency, tier.cost_amount)
        : !tier.subscription_count ? t("tier_cost_unknown")
        : tier.api_equivalent_amount != null && tier.api_equivalent_currency
          ? t("tier_subscription_estimate", { cost: formatCurrencyAmount(tier.api_equivalent_currency, tier.api_equivalent_amount) })
          : t("tier_subscription")}
      {!!tier.unpriced_count && <span> · {t("tier_unpriced", { count: tier.unpriced_count })}</span>}
    </p>)}
    {admission.units.filter((u) => !u.admitted && !withheld.includes(u)).map((unit) =>
      unit.problems.map((problem, i) => <div key={unit.unit_id + i}>
        <b className="font-mono">{unit.unit_id}</b> · {problem.message || t(`problem_${problem.code}`, {
          ...problem.params, defaultValue: t(`problem_fallback_${problem.action ?? "none"}`, { defaultValue: t("problem_fallback_unknown") }),
        })}
        {problem.action && problem.action !== "none" && <span> {t(`action_${problem.action}`, { defaultValue: "" })}</span>}
        {problem.detail && problem.detail !== problem.message && <details><summary>{t("technical_detail")}</summary>{problem.detail}</details>}
      </div>))}
    {withheld.length > 0 && <p>{t("admission_withheld_title", { count: withheld.length })} {withheld.map((u) => <EpisodeItemRef key={u.unit_id} itemId={u.unit_id} />)}</p>}
  </div>;
}
