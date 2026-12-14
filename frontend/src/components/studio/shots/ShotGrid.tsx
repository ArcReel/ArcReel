import { useEffect, useMemo, useRef, useState } from "react";
import type { TFunction } from "i18next";
import { useTranslation } from "react-i18next";
import { Bot, CheckSquare, Sparkles, X } from "lucide-react";
import { cn } from "cn";
import { API } from "@/api";
import { CrossfadeImage } from "@/components/canvas/shared/CrossfadeImage";
import { BatchAdmissionSummary } from "@/components/workflow/BatchAdmissionSummary";
import { Button } from "@/components/ui/button";
import { ButtonGroup } from "@/components/ui/button-group";
import { useShotEstimate, ShotDurationConfirmation, ShotEstimateFailure } from "./ShotEstimate";
import { composerDraftKey, useAssistantStore } from "@/stores/assistant-store";
import { useProjectsStore } from "@/stores/projects-store";
import type { GenerationEstimate, GenerationEstimateRequest, GenerationSubmission } from "@/types";
import { estimateTotalText, memberReceiptText, shotSkipReasonText, quotedCostText } from "@/components/shared/generation/generation-text";
import { useBatchReceipt } from "../useBatchReceipt";
import { NEW_SESSION } from "../agent/useStudioSessionRoute";
import { useStudio, useStudioProject } from "../studio-context";
import { useStudioScrollMemory, useStudioStore } from "../studio-store";
import { matchesShot, useShotsView, type EpisodeScriptRead, type ShotFacts } from "./episode-shots";
import { isDirty, isShotDraftPending, shotDraftKey, useShotDrafts } from "./shot-draft";
import { reviewableGrids, useEpisodeGrids } from "./ShotGridSplit";
import { ShotFilterControls } from "./ShotFilter";

type BatchAction = "storyboard" | "video";

/**
 * 全集网格：只盖住舞台。点「选择」后才出现勾选；批量栏只作用于勾选集合，与付费按钮共用同一份逐镜估算。
 */
export function ShotGrid({ read }: { read: EpisodeScriptRead }) {
  const { t } = useTranslation("dashboard");
  const { location, go } = useStudio();
  const [view, updateView] = useShotsView();
  const fingerprint = useProjectsStore((s) => s.getAssetFingerprint);
  const visible = read.shots.filter((shot) => matchesShot(shot, view));
  const selected = location.selection?.kind === "shot" ? location.selection.shot_id : null;
  const picked = new Set(view.picked);
  // 勾选存在视图状态里，返回原处、排序或删镜后按当前剧本过滤并保持剧本顺序再交给估算。
  const pickedIds = useMemo(() => {
    const chosen = new Set(view.picked);
    return read.shots.filter((shot) => chosen.has(shot.id)).map((shot) => shot.id);
  }, [read.shots, view.picked]);
  const reference = read.kind === "video_units";
  const scrollKey = `shots.grid:${location.episode}`;
  const scroll = useStudioScrollMemory<HTMLDivElement>(scrollKey);
  const [restoring] = useState(() => !!useStudioStore.getState().pendingScroll[scrollKey]);
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    heading.current?.focus({ preventScroll: true });
    // 长集打开时把当前镜头滚进视野，不必从顶部找起。
    const shot = new URLSearchParams(window.location.search).get("shot");
    if (shot && !restoring) heading.current?.closest("section")?.querySelector(`ul [data-shot-id="${CSS.escape(shot)}"]`)?.scrollIntoView({ block: "nearest" });
    return () => {
      // 焦点随网格一起消失时（落回 body）才接管：落到胶片条上的当前镜头，没有则回到打开网格的位置。
      requestAnimationFrame(() => {
        if (document.activeElement && document.activeElement !== document.body) return;
        const shot = new URLSearchParams(window.location.search).get("shot");
        const tile = shot ? document.querySelector<HTMLElement>(`[data-testid="shot-strip-scroll"] [data-shot-id="${CSS.escape(shot)}"]`) : null;
        (tile ?? (opener?.isConnected ? opener : null))?.focus({ preventScroll: true });
      });
    };
  }, [restoring]);

  const toggle = (id: string) => {
    const next = new Set(picked);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    // 按本集顺序保存，估算与交接的清单顺序与画面一致。
    updateView({ picked: read.shots.map((shot) => shot.id).filter((key) => next.has(key)) });
  };

  return (
    <section data-testid="shot-grid" aria-labelledby="shot-grid-title"
      className="surface-island absolute inset-0 z-sticky flex min-h-0 flex-col">
      <div className="flex shrink-0 flex-wrap items-center gap-2 border-b border-border px-3 py-2">
        <h3 id="shot-grid-title" ref={heading} tabIndex={-1} className="mr-auto text-sm font-semibold outline-none">
          {t("shots_grid_title", { count: visible.length })}
        </h3>
        <ShotFilterControls reference={read.kind === "video_units"} total={read.shots.length} shown={visible.length} />
        {view.selecting ? (
          <>
            <Button size="sm" variant="ghost" disabled={!visible.length}
              onClick={() => updateView({ picked: visible.map((shot) => shot.id) })}>
              {t("shots_select_all_shown", { count: visible.length })}
            </Button>
            <Button size="sm" variant="ghost" disabled={!picked.size} onClick={() => updateView({ picked: [] })}>{t("shots_select_clear")}</Button>
            <Button size="sm" variant="secondary" onClick={() => updateView({ selecting: false, picked: [] })}>{t("shots_select_done")}</Button>
          </>
        ) : (
          <Button size="sm" variant="outline" onClick={() => updateView({ selecting: true })}>
            <CheckSquare aria-hidden />{t("shots_select")}
          </Button>
        )}
        <Button size="icon-sm" variant="ghost" aria-label={t("shots_grid_close")} title={t("shots_grid_close")}
          onClick={() => updateView({ grid: false, selecting: false, picked: [] })}>
          <X aria-hidden />
        </Button>
      </div>
      <div ref={scroll} className="relative min-h-0 flex-1 overflow-y-auto p-3">
        {visible.length === 0 ? <p className="text-sm text-muted-foreground">{t("shots_no_results")}</p> : (
          <ul className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,10rem),1fr))] gap-2">
            {visible.map((shot) => {
              const thumb = shot.thumbnail
                ? API.getFileUrl(location.project, shot.thumbnail, fingerprint(shot.thumbnail), { width: 320 })
                : null;
              const checked = picked.has(shot.id);
              return (
                <li key={shot.id} className="min-w-0">
                  <button
                    type="button"
                    data-shot-id={shot.id}
                    {...(view.selecting ? { role: "checkbox", "aria-checked": checked } : { "aria-pressed": shot.id === selected })}
                    aria-label={shot.id}
                    onClick={() => view.selecting ? toggle(shot.id) : (go({ ...location, selection: { kind: "shot", shot_id: shot.id } }), updateView({ grid: false }))}
                    className={cn(
                      "relative flex w-full flex-col overflow-hidden rounded-lg border border-border bg-card text-left outline-none focus-visible:ring-3 focus-visible:ring-ring/50",
                      (view.selecting ? checked : shot.id === selected) && "border-primary ring-2 ring-primary",
                    )}
                  >
                    <span className="flex aspect-video w-full items-center justify-center overflow-hidden bg-muted">
                      <CrossfadeImage
                        src={thumb}
                        alt=""
                        className="object-contain"
                        loading="lazy"
                        fallback={<span className="line-clamp-3 px-2 text-xs text-muted-foreground wrap-anywhere">{shot.excerpt}</span>}
                      />
                    </span>
                    <span className="flex items-center gap-1.5 px-2 py-1 text-xs">
                      {view.selecting && (
                        <span aria-hidden className={cn("size-3.5 shrink-0 rounded-sm border border-input", checked && "border-primary bg-primary")} />
                      )}
                      <span className="font-mono font-semibold">{shot.id}</span>
                      <span className="ml-auto text-muted-foreground">
                        {[shot.image ? t("shots_badge_image") : null, shot.video ? t("shots_badge_video") : null].filter(Boolean).join(" · ")}
                      </span>
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </div>
      {view.selecting && <BatchBar picked={pickedIds} shots={read.shots} reference={reference} />}
    </section>
  );
}

function BatchBar({ picked: chosen, shots, reference }: { picked: string[]; shots: ShotFacts[]; reference: boolean }) {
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
  const grids = useEpisodeGrids(supportsGrid);
  const [action, setAction] = useState<BatchAction>(reference ? "video" : "storyboard");
  const [redo, setRedo] = useState(false);
  const [gridSelected, setGrid] = useState(false);
  const grid = supportsGrid && gridSelected;
  const key = JSON.stringify([location.project, episode, action, redo, grid, chosen, picked]);
  const { busy, receipt: shown, clear, submit } = useBatchReceipt<ShotReceipt>(location.project, key);
  // 空选不请求：unit_ids 省略即全集，不能作为空选的退化。
  const selection = useMemo<GenerationEstimateRequest | null>(() => {
    if (!picked.length) return null;
    const base = { scope: "batch", episode_id: episode, unit_ids: picked, force: redo } as const;
    return action === "storyboard"
      ? { ...base, action, ...(grid ? { storyboard_method: "grid" as const } : {}) }
      : { ...base, action };
  }, [action, episode, grid, picked, redo]);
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
    calls: estimate.calls?.length ?? estimate.targets.length,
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
    }));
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
    <div data-testid="shot-batch" className="glass-surface relative max-h-[60%] shrink-0 space-y-2 overflow-y-auto border-t border-border p-3 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        {!reference && <ButtonGroup aria-label={t("shots_batch_action")}>
          {(["storyboard", "video"] as const).map((option) => (
            <Button key={option} size="sm" variant={action === option ? "secondary" : "ghost"} aria-pressed={action === option}
              onClick={() => setAction(option)}>{t(option === "storyboard" ? "shots_preview_image" : "shots_preview_video")}</Button>
          ))}
        </ButtonGroup>}
        <ButtonGroup aria-label={t("shots_batch_mode")}>
          {([false, true] as const).map((option) => (
            <Button key={String(option)} size="sm" variant={redo === option ? "secondary" : "ghost"} aria-pressed={redo === option}
              onClick={() => setRedo(option)}>{t(option ? "shots_batch_redo" : "shots_batch_missing")}</Button>
          ))}
        </ButtonGroup>
        {supportsGrid && action === "storyboard" && (
          <ButtonGroup aria-label={t("shots_batch_method")}>
            {([false, true] as const).map((option) => (
              <Button key={String(option)} size="sm" variant={grid === option ? "secondary" : "ghost"} aria-pressed={grid === option}
                onClick={() => setGrid(option)}>{t(option ? "shots_batch_grid" : "shots_batch_single")}</Button>
            ))}
          </ButtonGroup>
        )}
      </div>
      {shown ? <BatchReceipt result={shown} /> : (
        <>
          {tiers && <ShotDurationConfirmation tiers={tiers} />}
          <p data-testid="shot-batch-summary" className="tabular-nums" aria-live="polite">
            {!chosen.length ? t("shots_batch_pick")
              : state?.status === "failed" ? <ShotEstimateFailure failure={state} />
              : state?.status === "loading" ? t("agent_approval_estimate_loading")
              : counts && t("shots_batch_counts", {
                  picked: chosen.length, fresh: counts.fresh, redone: counts.redone, skipped: counts.skipped,
                })}
            {counts && counts.calls > 0 && action === "storyboard" && grid ? ` · ${t("shots_batch_calls", { count: counts.calls })}` : ""}
          </p>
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
                    : shotSkipReasonText(row.reason, action, grid)}</li>
                ))}
              </ul>
            </details>
          )}
        </>
      )}
      <div className="flex flex-wrap items-center justify-end gap-2">
        {shown ? (
          <Button size="sm" variant="outline" onClick={clear}>{t("common:close")}</Button>
        ) : (
          <>
            <Button size="sm" variant="outline" disabled={!estimate?.targets.length || busy || (tiers && !tiers.checked)} onClick={handoff}>
              <Bot aria-hidden />{t("shots_handoff")}
            </Button>
            <Button size="sm" className="h-auto min-h-7 whitespace-normal" disabled={!estimate?.targets.length || busy || (tiers && !tiers.checked)}
              onClick={generate}>
              <Sparkles aria-hidden />
              <span>{t(redo ? "shots_batch_submit_redo" : "shots_batch_submit", { count: estimate?.targets.length ?? 0 })}</span>
              {state && state.status !== "failed" && <span className="tabular-nums">{estimateTotalText(state)}</span>}
            </Button>
          </>
        )}
      </div>
    </div>
  );
}

type ShotReceipt = ReturnType<typeof shotReceipt>;

function shotReceipt(result: GenerationSubmission, chosen: string[], preview: GenerationEstimate["skipped"], t: TFunction<"dashboard">, reasonText: (code: string) => string) {
  const { members, skipped } = result.generation_batch;
  // 一张联合图对应多镜：按真实任务号去重计数，复用的已有任务不算本次新建。
  const created = new Set(members.filter((m) => m.receipt === "submitted" && m.task_id).map((m) => m.task_id));
  const blocked = result.batch_admission && result.batch_admission.decision !== "admitted" ? result.batch_admission : null;
  const reasons = new Map(preview.map((row) => [row.unit_id, row.reason]));
  for (const row of skipped) reasons.set(row.unit_id, "reuse");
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
      {result.blocked && <BatchAdmissionSummary admission={result.blocked} />}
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
  const action = t(scope.action === "storyboard" ? (scope.grid ? "shots_handoff_action_grid" : "shots_handoff_action_storyboard") : "shots_handoff_action_video");
  const mode = t(scope.redo ? "shots_batch_redo" : "shots_batch_missing");
  // 只交接可执行的镜头；没有可执行镜头时按钮不可用。
  const lines = [
    t("shots_handoff_intro", { episode: scope.episode, action, mode }),
    t("shots_handoff_ready", { ids: estimate.targets.map((row) => row.unit_id).join(t("shots_id_separator")) }),
  ];
  if (estimate.skipped.length) {
    lines.push(t("shots_handoff_skipped"));
    for (const row of estimate.skipped) lines.push(t("shots_handoff_skip_item", { id: row.unit_id, reason: shotSkipReasonText(row.reason, scope.action, scope.grid) }));
    lines.push(t("shots_handoff_diagnose"));
  }
  return lines.join("\n");
}
