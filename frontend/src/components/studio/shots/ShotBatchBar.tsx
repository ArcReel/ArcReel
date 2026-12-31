import { isDraftUpgradable } from "../shared/DraftBadge";
import { quotedUpgradeSources, UpgradeResolutionSelect, VideoIntentControl } from "./DraftUpgradeControls";
import { ShotCountSelect } from "./MediaSpecControl";
import { NarrationSetup, narrationText, useNarrationSetup } from "./NarrationAction";
import { useShotsView, type EpisodeScriptRead } from "./episode-shots";
import type { WorkflowAdmission } from "@/types/workflow";
import { formatCurrencyAmount } from "@/utils/providers/cost-format";
import { useMemo, useState, type ReactNode } from "react";
import type { TFunction } from "i18next";
import { useTranslation } from "react-i18next";
import { ChevronDown, ChevronRight } from "lucide-react";
import { cn } from "cn";
import { Button } from "@/components/ui/button";
import { EpisodeItemRef } from "@/components/shared/episode-item/EpisodeItemRef";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { useShotEstimate, ShotDurationConfirmation, ShotEstimateFailure, ShotSubmitButton } from "./ShotEstimate";
import { composerDraftKey, useAssistantStore } from "@/stores/assistant-store";
import { useProjectsStore } from "@/stores/projects-store";
import type { GenerationEstimate, GenerationEstimateRequest, GenerationSubmission } from "@/types";
import { type SkipReason, estimateButtonCostText, memberReceiptText, shotSkipReasonText, quotedCostText } from "@/components/shared/generation/generation-text";
import { useBatchReceipt } from "../useBatchReceipt";
import { NEW_SESSION } from "../agent/useStudioSessionRoute";
import { useModelCapabilities } from "@/hooks/useModelCapabilities";
import { useStudio, useStudioProject } from "../studio-context";
import { isDirty, isShotDraftPending, shotDraftKey, useShotDrafts } from "./shot-draft";
import { reviewableGrids, useEpisodeGrids } from "./ShotGridSplit";

type BatchAction = "storyboard" | "video" | "video_upgrade" | "narration";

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
  const [{ selecting, filter }, updateView] = useShotsView();
  const [action, setAction] = useState<BatchAction>(filter === "draft_video" ? "video_upgrade" : reference ? "video" : "storyboard");
  const narration = action === "narration";
  const upgrade = action === "video_upgrade";
  const setup = useNarrationSetup(narration);
  const needsSetup = narration && setup !== "ready";
  const hasDraftShots = useMemo(() => shots.some((shot) => shot.status?.current_video_role === "draft"), [shots]);
  const videoCaps = useModelCapabilities({
    projectName: location.project,
    usesReferenceImages: reference,
    enabled: action === "video",
  });
  const [videoDraftMode, setVideoDraftMode] = useState<"final" | "draft">("final");
  const draftVideo = action === "video" && Boolean(videoCaps.draft?.supported) && videoDraftMode === "draft";
  const videoResolution = action === "video" && videoCaps.draft?.supported && videoCaps.draft.trigger === "resolution"
    ? (draftVideo
      ? videoCaps.draft.draft_resolutions[0]
      : (videoCaps.resolvedResolution && videoCaps.draft.draft_resolutions.includes(videoCaps.resolvedResolution)
        ? videoCaps.draft.upgrade_resolutions[0]
        : undefined))
    : undefined;
  const upgradeResolutions = useMemo(() => {
    const pickedSet = new Set(picked);
    const seen = new Set<string>();
    for (const shot of shots) {
      if (!pickedSet.has(shot.id) || shot.status?.current_video_role !== "draft" ||
          !isDraftUpgradable(shot.status.current_video_draft_status)) continue;
      for (const res of shot.status.current_video_draft_upgrade_resolutions ?? []) {
        seen.add(res);
      }
    }
    return [...seen];
  }, [picked, shots]);
  const [selectedUpgradeRes, setSelectedUpgradeRes] = useState("1080p");
  const upgradeRes = upgradeResolutions.includes(selectedUpgradeRes) ? selectedUpgradeRes : upgradeResolutions[0];
  const actions: { value: BatchAction; label: string }[] = [];
  if (!reference) actions.push({ value: "storyboard", label: t("shots_preview_image") });
  actions.push({ value: "video", label: t("shots_preview_video") });
  if (upgrade || hasDraftShots) {
    actions.push({ value: "video_upgrade", label: t("shots_batch_action_upgrade") });
  }
  if (narration || project?.content_mode !== "drama" || project.narration_delivery === "use_tts" ||
      shots.some(shot => narrationText(read.kind, shot.row))) {
    actions.push({ value: "narration", label: t("narration_section") });
  }
  const [count, setCount] = useState(1);
  const [redo, setRedo] = useState(false);
  const [gridSelected, setGrid] = useState(false);
  const grid = action === "storyboard" && supportsGrid && gridSelected;
  // 退场时仍在显示上次勾选，异步回执从退出选择这一刻起交给通知。
  const key = JSON.stringify([selecting, location.project, episode, action, redo, grid, draftVideo, upgradeRes, chosen, picked]);
  const { busy, receipt: shown, clear, submit } = useBatchReceipt<ShotReceipt>(location.project, key);
  // 空选不请求：unit_ids 省略即全集，不能作为空选的退化。
  const selection = useMemo<GenerationEstimateRequest | null>(() => {
    if (!picked.length || needsSetup || (action === "video" && videoCaps.loading)) return null;
    if (action === "narration") return {
      scope: "batch", action: "narration_audio", episode_id: episode, unit_ids: picked, force: redo,
    };
    if (action === "video_upgrade") return {
      scope: "batch",
      action: "video_upgrade",
      episode_id: episode,
      unit_ids: picked,
      force: false,
      ...(upgradeRes ? { resolution: upgradeRes } : {}),
    };
    const base = { scope: "batch", episode_id: episode, unit_ids: picked, force: redo, ...(count > 1 ? { count } : {}) } as const;
    return action === "storyboard"
      ? { ...base, action, ...(grid ? { storyboard_method: "grid" as const } : {}) }
      : { ...base, action, ...(draftVideo ? { draft: true } : {}), ...(videoResolution ? { resolution: videoResolution } : {}) };
  }, [action, count, draftVideo, episode, grid, needsSetup, picked, redo, upgradeRes, videoCaps.loading, videoResolution]);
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
  const generate = () => {
    if (request?.scope !== "batch" || !request.unit_ids || !estimate?.targets.length || (tiers && !tiers.checked)) return;
    // 仅提交本轮报价放行的勾选项。即使其他窗口刚好释放占用，也不能扩大计费范围。
    const ready = new Set(estimate.targets.map((row) => row.unit_id));
    const unit_ids = picked.filter((id) => ready.has(id));
    const batch = request.action === "video_upgrade"
      ? { ...request, unit_ids, ...quotedUpgradeSources(estimate.targets) }
      : { ...request, unit_ids };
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
    if (!estimate?.targets.length || !request) return;
    const text = handoffText(estimate, request, action, t);
    const assistant = useAssistantStore.getState();
    const session = location.session && location.session !== NEW_SESSION ? location.session : null;
    const draftKey = composerDraftKey(location.project, session);
    // 新草稿只带本集范围，不附当前画面的单镜引用；已有草稿与其冻结引用原样保留，交接内容追加在末尾。
    if (!assistant.composerDrafts[draftKey]?.text.trim()) assistant.setComposerReference(draftKey, { kind: "episode", episode_id: episode });
    if (!location.session) assistant.setIsDraftSession(true);
    assistant.setInput(text);
    openFocus({ kind: "session", session_id: location.session ?? NEW_SESSION });
  };

  const targetCount = estimate?.targets.length ?? 0;
  const blocked = !targetCount || busy || Boolean(tiers && !tiers.checked);
  const cost = narration ? null : estimateButtonCostText(state);
  const countUnit = grid ? "shots_batch_count_grid" : action === "video" ? "shots_batch_count_videos" : "shots_batch_count_images";
  const label = state?.status === "loading" || (action === "video" && videoCaps.loading && picked.length)
    ? t("agent_approval_estimate_loading")
    : !targetCount ? t(upgrade ? "shots_batch_upgrade_empty" : "shots_batch_empty")
    : t(upgrade ? "shots_batch_submit_upgrade"
      : narration ? "narration_batch_generate"
      : draftVideo ? (redo ? "shots_batch_submit_draft_redo" : "shots_batch_submit_draft")
      : action === "video" ? (redo ? "shots_batch_submit_final_redo" : "shots_batch_submit_final")
      : redo ? "shots_batch_submit_redo" : "shots_batch_submit", { count: targetCount });
  const buttons = (
    <div className="ml-auto flex flex-wrap items-center justify-end gap-2">
      <Button size="sm" variant="outline" disabled={blocked} onClick={handoff}>{t("shots_handoff")}</Button>
      <ShotSubmitButton size="sm" className="h-auto min-h-8 flex-wrap whitespace-normal max-md:max-w-full"
        disabled={blocked} onClick={generate} label={label} cost={cost} />
    </div>
  );

  const redoExpired = (ids: string[]) => {
    updateView({ picked: ids });
    setAction("video");
    setRedo(true);
    setCount(1);
    setVideoDraftMode("final");
  };

  return (
    <div data-testid="shot-batch" className="glass-surface relative flex min-h-0 flex-col overflow-hidden rounded-2xl text-sm [&_.shot-seg_button]:h-6 [&_.shot-seg_button]:px-2 [&_.shot-seg_button]:text-xs">
      <div className="min-h-0 space-y-2.5 overflow-y-auto p-3 max-md:overscroll-contain max-md:wrap-anywhere max-md:[&_.shot-seg]:max-w-full max-md:[&_.sg-seg-label]:whitespace-normal">
        <div className="flex flex-wrap items-center justify-between gap-2">
          {actions.length > 1 && <SegmentedControl<BatchAction> variant="square" className="shot-seg"
            label={t("shots_batch_action")} value={action} onChange={setAction} options={actions} />}
          <div className="ml-auto flex flex-wrap items-center justify-end gap-2">
            {!upgrade && <SegmentedControl className="shot-seg" variant="square" label={t("shots_batch_mode")}
              value={redo ? "redo" : "missing"} onChange={v => setRedo(v === "redo")}
              options={[{ value: "missing", label: t("shots_batch_missing") }, { value: "redo", label: t("shots_batch_redo") }]} />}
            {supportsGrid && action === "storyboard" && <SegmentedControl className="shot-seg" variant="square" label={t("shots_batch_method")}
              value={grid ? "grid" : "single"} onChange={v => setGrid(v === "grid")}
              options={[{ value: "single", label: t("shots_batch_single") }, { value: "grid", label: t("shots_batch_grid") }]} />}
            {action === "video" && videoCaps.draft?.supported && (
              <VideoIntentControl value={videoDraftMode} draft={videoCaps.draft.draft_resolutions[0]}
                onChange={next => { if (next !== "upgrade") setVideoDraftMode(next); }} />
            )}
            {upgrade && upgradeRes && <UpgradeResolutionSelect batch resolutions={upgradeResolutions} value={upgradeRes}
              onChange={setSelectedUpgradeRes} disabled={busy} />}
            {!shown && !narration && !upgrade && <ShotCountSelect unit={countUnit} count={count} change={setCount} disabled={busy} />}
          </div>
        </div>
        {shown ? <div className="flex items-start justify-between gap-2 border-t border-border/50 pt-2">
          <BatchReceipt result={shown} />
          <Button size="sm" variant="outline" onClick={clear}>{t("common:close")}</Button>
        </div> : needsSetup ? <NarrationSetup mode={setup} surface="batch" /> : <>
          <BatchSummary key={JSON.stringify([location.project, episode, action, chosen])} picked={chosen.length} estimate={estimate} shots={shots}
            action={action} grid={grid} resolution={upgradeRes} busy={busy} redoExpired={redoExpired}
            quantity={!upgrade && !narration && count > 1 ? t(countUnit, { count }) : undefined}>
            {buttons}
          </BatchSummary>
          {state?.status === "failed" && <ShotEstimateFailure failure={state} />}
          {tiers && <ShotDurationConfirmation tiers={tiers} />}
          {splittable.length > 0 && (
            <p data-testid="shot-batch-grid-hint" className="text-xs text-muted-foreground wrap-anywhere">
              {t("shots_batch_grid_hint", { ids: splittable.join(t("shots_id_separator")) })}
            </p>
          )}
        </>}
      </div>
    </div>
  );
}

function batchSkipLabel(row: GenerationEstimate["skipped"][number], action: BatchAction, grid: boolean,
  resolution: string | undefined, t: TFunction<"dashboard">) {
  if (row.request_duration_seconds) return t("agent_approval_confirm_duration", {
    seconds: row.request_duration_seconds, cost: quotedCostText(row),
  });
  if (row.reason === "unsaved") return t("shots_unsaved");
  if (row.reason === "reuse" && action === "video") return t("shots_batch_has_video");
  if (row.reason === "reuse" && action === "storyboard") return t("shots_batch_has_image");
  if (row.reason === "tts_not_applicable") return t("shots_batch_no_narration");
  if (action !== "video_upgrade") return shotSkipReasonText(row, action, grid);
  switch (row.reason) {
    case "draft_expired": return t("video_draft_badge_expired");
    case "draft_invalidated": return t("video_draft_badge_invalidated");
    case "already_final":
    case "not_draft": return t("shots_batch_already_final");
    case "draft_ref_missing": return t("shots_batch_missing_source");
    case "draft_upgrade_unsupported": return t("shots_batch_unsupported");
    case "draft_resolution_unsupported": return resolution
      ? t("shots_batch_unsupported_res", { resolution: resolution.replace(/k$/, "K") })
      : t("shots_batch_unsupported");
    case "draft_provider_mismatch":
    case "draft_endpoint_mismatch":
    case "draft_model_mismatch":
    case "draft_base_url_mismatch":
    case "draft_credential_mismatch": return t("video_draft_badge_incompatible");
    default: return shotSkipReasonText(row, "video_upgrade");
  }
}

function BatchSummary({ picked, estimate, shots, resolution, busy, redoExpired, action, grid, quantity, children }: {
  action: BatchAction; grid: boolean; quantity?: string; children: ReactNode;
  picked: number; estimate: GenerationEstimate | null; shots: EpisodeScriptRead["shots"];
  resolution?: string; busy: boolean; redoExpired: (ids: string[]) => void;
}) {
  const { t } = useTranslation("dashboard");
  const [expanded, setExpanded] = useState<boolean>();
  const skipped = estimate?.skipped ?? [];
  const open = expanded ?? !estimate?.targets.length;
  const targets = new Set(estimate?.targets.map(row => row.unit_id));
  const urgent = action === "video_upgrade"
    ? shots.filter(shot => targets.has(shot.id) && shot.status?.current_video_draft_status === "expiring_soon").length : 0;
  const groups = new Map<string, { ids: string[]; expired: boolean }>();
  for (const row of skipped) {
    const label = batchSkipLabel(row, action, grid, resolution, t);
    const group = groups.get(label) ?? { ids: [], expired: action === "video_upgrade" && row.reason === "draft_expired" };
    group.ids.push(row.unit_id);
    groups.set(label, group);
  }
  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border/50 pt-2 text-xs">
        <div data-testid="shot-batch-summary" className="flex flex-wrap items-center gap-1.5 text-muted-foreground tabular-nums" aria-live="polite">
          {picked ? [t("shots_batch_selected", { picked }), quantity, grid && t("shots_batch_grid_flow_short")].filter(Boolean).join(" · ")
            : t("shots_batch_pick")}
          {skipped.length > 0 && <>
            <span aria-hidden>·</span>
            <Button variant="link" size="xs" className="px-1" aria-expanded={open} onClick={() => setExpanded(!open)}>
              {t("shots_batch_skip_count", { count: skipped.length })}
              <ChevronDown aria-hidden className={cn(open && "rotate-180")} />
            </Button>
          </>}
          {urgent > 0 && <span className="rounded-full bg-warn/10 px-2 py-0.5 text-warn">
            {t("shots_batch_expiring", { count: urgent })}
          </span>}
        </div>
        {children}
      </div>
      {open && skipped.length > 0 && (
        <dl className="grid max-h-28 grid-cols-[auto_1fr] items-baseline gap-x-3 gap-y-1 overflow-y-auto border-t border-border/50 pt-2 text-xs">
          {Array.from(groups, ([label, { ids, expired }]) => (
            <div className="contents" key={label}>
              <dt className="max-w-40 wrap-anywhere">{label}</dt>
              <dd className="flex min-w-0 flex-wrap items-center gap-x-2">
                <span className="font-mono text-muted-foreground wrap-anywhere">{ids.join(t("shots_id_separator"))}</span>
                {expired && (
                  <Button variant="link" size="xs" className="px-0" disabled={busy} onClick={() => redoExpired(ids)}>
                    {t("shots_batch_redo_expired", { count: ids.length })}<ChevronRight aria-hidden />
                  </Button>
                )}
              </dd>
            </div>
          ))}
        </dl>
      )}
    </>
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
  request: GenerationEstimateRequest,
  action: BatchAction,
  t: TFunction<"dashboard">,
) {
  const grid = request.action === "storyboard" && request.storyboard_method === "grid";
  const label = t(
    request.action === "narration_audio" ? "narration_section"
      : request.action === "video_upgrade" ? "shots_handoff_action_video_upgrade"
      : request.action === "video" ? "shots_handoff_action_video"
      : grid ? "shots_handoff_action_grid" : "shots_handoff_action_storyboard",
  );
  const mode = t(request.force ? "shots_batch_redo" : "shots_batch_missing");
  const count = estimate.count_per_target ?? request.count ?? 1;
  // 只交接可执行的镜头；没有可执行镜头时按钮不可用。
  const lines = [
    t("shots_handoff_intro", { episode: request.episode_id, action: label, mode }),
    ...(request.action === "video" ? [t(request.draft ? "video_stage_mode_draft" : "video_stage_mode_final")] : []),
    ...(request.resolution ? [t("resolution_label") + " · " + request.resolution.replace(/k$/, "K")] : []),
    ...(count > 1 ? [t("candidate_count") + " · " + count] : []),
    t("shots_handoff_ready", { ids: estimate.targets.map((row) => row.unit_id).join(t("shots_id_separator")) }),
  ];
  if (estimate.skipped.length) {
    lines.push(t("shots_handoff_skipped"));
    for (const row of estimate.skipped) lines.push(t("shots_handoff_skip_item", { id: row.unit_id, reason: shotSkipReasonText(row, action, grid) }));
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
