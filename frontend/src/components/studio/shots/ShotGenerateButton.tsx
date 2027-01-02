import { createPortal } from "react-dom";
import { useEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from "react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { enqueueGeneration } from "@/actions/generation";
import { Button } from "@/components/ui/button";
import { useAppStore } from "@/stores/app-store";
import { isResourceBusy, useActiveResourceIds } from "@/stores/tasks-store";
import type { GenerationEstimateRequest } from "@/types";
import { errMsg } from "@/utils/async";
import { estimateButtonCostText, memberReceiptText, skipReasonText, shotSkipReasonText } from "@/components/shared/generation/generation-text";
import { StudioSelect } from "../shared/StudioSelect";
import { useStudio } from "../studio-context";
import type { ShotFacts } from "./episode-shots";
import { NEEDS_VIDEO_MODEL, ShotDurationConfirmation, ShotEstimateFailure, ShotSubmitButton, useShotEstimate } from "./ShotEstimate";

type CountUnit = "shots_count_images" | "shots_count_videos" | "shots_batch_count_images" | "shots_batch_count_grid" | "shots_batch_count_videos";

function InlineShotCountSelect({ unit, count, change, disabled }: {
  unit: CountUnit; count: number; change: (count: number) => void; disabled: boolean;
}) {
  const { t } = useTranslation("dashboard");
  return <StudioSelect label={t("shots_count_label")} value={String(count)} onChange={v => change(Number(v))}
    className="shrink-0 rounded-lg border-border/70 px-2 tabular-nums data-[size=default]:h-7"
    disabled={disabled} options={Array.from({ length: 8 }, (_, i) => ({
      value: String(i + 1), label: t(unit, { count: i + 1 }),
    }))} />;
}

export function GenerateButton({
  renderSpec,
  hasSpecOptions,
  library,
  extraIds,
  resource,
  shot,
  disabled,
  dirty,
  snap,
  retry,
  secondary,
  footer,
  setupHint,
  preview,
  videoMode,
  resolution,
  focusGenerateRef,
}: {
  extraIds?: string[];
  renderSpec?: (unpriced: boolean) => ReactNode;
  hasSpecOptions?: boolean;
  library?: ReactNode;
  footer?: boolean;
  setupHint?: string | null;
  preview?: HTMLElement | null;
  secondary?: boolean;
  retry?: boolean;
  videoMode?: "final" | "draft";
  resolution?: string;
  focusGenerateRef?: RefObject<boolean>;
  resource: "storyboard" | "video" | "reference_video";
  shot: ShotFacts;
  disabled: boolean;
  dirty: boolean;
  snap?: (seconds: number) => void;
}) {
  const { t } = useTranslation("dashboard");
  const { location } = useStudio();
  const project = location.project;
  const episode = location.episode;
  const action = resource === "reference_video" ? "video" : resource;
  const existing = action === "storyboard" ? !!shot.image : !!shot.video;
  const running = useActiveResourceIds(resource, project).has(shot.id);
  const [busy, setBusy] = useState(false);
  const [count, setCount] = useState(1);
  const button = useRef<HTMLButtonElement>(null);
  const draftMode = videoMode === "draft";
  const stale = shot.status?.storyboard_status === "stale";
  const needsFreshImage = resource === "video" && stale;
  // 估算与提交共用这一份请求；换镜后键变化，旧镜的报价不会显示在新镜上。
  const selection = useMemo<GenerationEstimateRequest | null>(
    () => (episode === null || disabled || dirty || needsFreshImage ? null : { scope: "single", action, episode_id: episode, unit_ids: [shot.id], force: existing, ...(count > 1 ? { count } : {}),
      ...(draftMode ? { draft: true } : {}),
      ...(resolution ? { resolution } : {}),
      ...(action === "storyboard" && extraIds?.length ? { extra_ref_material_ids: extraIds } : {}) }),
    [action, count, draftMode, resolution, extraIds, disabled, dirty, episode, existing, needsFreshImage, shot.id],
  );
  const { request, state, tiers } = useShotEstimate(selection);
  const estimate = state?.status === "ready" ? state.estimate : null;
  const skipped = estimate && estimate.targets.length === 0 ? estimate.skipped[0] : undefined;
  const needsModel =
    action === "video"
      ? !!skipped && NEEDS_VIDEO_MODEL.has(skipped.reason)
      : skipped?.reason === "image_default_model_not_set";
  const redo = existing && !(videoMode === "final" && shot.status?.current_video_role === "draft");
  const videoLabel = draftMode ? "shots_video_draft" : videoMode === "final" ? "shots_video_final" : "shots_video";
  const label = retry ? t("common:retry")
    : action === "video" ? t(`${videoLabel}_${redo ? "redo" : "new"}${count > 1 ? "_multiple" : ""}`, { count })
    : stale ? t("shots_storyboard_update")
    : !existing ? t("shots_storyboard_new")
    : count > 1 ? t("shots_storyboard_redo_multiple", { count }) : t("shots_storyboard_redo");
  const cost = estimateButtonCostText(state);
  const unit = action === "storyboard" ? "shots_count_images" : "shots_count_videos";

  const submit = async () => {
    if (!request || busy) return;
    if (isResourceBusy(resource, project, shot.id)) {
      useAppStore.getState().pushToast(t("candidate_conflict"), "info");
      return;
    }
    setBusy(true);
    const { pushToast } = useAppStore.getState();
    try {
      const { generation_batch: batch } = await enqueueGeneration(project, request);
      if (batch.members.some(m => m.receipt === "submitted" && m.task_id)) setCount(1);
      const member = batch.members[0];
      const submitted = member?.receipt === "submitted" && !!member.task_id;
      pushToast(`${shot.id} · ${member ? memberReceiptText(member, (reason) => shotSkipReasonText(reason, action)) : skipReasonText({ reason: "reuse" })}`, submitted ? "success" : "info");
    } catch (error) {
      pushToast(errMsg(error), "error");
    } finally {
      setBusy(false);
    }
  };
  const blocked = !!setupHint || needsFreshImage || disabled || dirty || running || busy || !estimate?.targets.length;
  useEffect(() => {
    if (!focusGenerateRef?.current || state?.status === "loading") return;
    focusGenerateRef.current = false;
    if (!blocked) button.current?.focus();
  }, [blocked, focusGenerateRef, state, videoMode]);
  const estimateFailure = !running && state?.status === "failed" && <ShotEstimateFailure failure={state} />;
  const skipHint = skipped && !(setupHint && needsModel) && !running && !skipped.request_duration_seconds
    ? shotSkipReasonText(skipped, action) : undefined;
  const title = needsFreshImage ? t("shots_video_needs_fresh_image") : skipHint;
  const hints = <>
    {setupHint && <p className="text-xs text-muted-foreground">{setupHint}</p>}
    {needsFreshImage && !setupHint && <p className="text-xs text-muted-foreground">{t("shots_video_needs_fresh_image")}</p>}
    {tiers && !running && <ShotDurationConfirmation tiers={tiers} snap={snap} />}
    {estimateFailure}
    {skipHint && <p className="text-xs text-muted-foreground wrap-anywhere">{skipHint}</p>}
  </>;
  const countPicker = !retry && !setupHint && (footer || !disabled || running || hasSpecOptions) && <InlineShotCountSelect unit={unit} count={count}
    change={setCount} disabled={disabled || running || busy} />;
  const unpriced = !!estimate?.targets.length && !cost &&
    !estimate.targets.every(target => target.billing_mode === "subscription");
  const actionButton = (
    <div className={footer ? "mt-auto flex w-full flex-col gap-2.5" : "min-w-0 flex-1 space-y-2.5"}>
      {footer && hints}
      {renderSpec && <div className="flex min-h-8 items-center justify-between gap-2">
        {renderSpec(unpriced)}
        {countPicker}
      </div>}
      <div className="flex items-center gap-2">
        {library}
        {!renderSpec && countPicker}
        <ShotSubmitButton
          label={running ? t("shots_generating") : label} cost={setupHint || running ? null : cost}
          ref={button}
          variant={setupHint || secondary ? "outline" : "default"}
          className={cn("h-auto min-h-9 min-w-0 flex-1 flex-wrap justify-center px-2 text-[0.8rem] whitespace-normal", footer && "py-2 disabled:opacity-90")}
          disabled={blocked}
          title={title}
          onClick={() => void submit()}
        />
      </div>
      {!footer && hints}
    </div>
  );
  return <>
    {actionButton}
    {preview && createPortal(
      <div className="flex min-w-0 flex-col items-center gap-1">
        <Button size="sm" className="rounded-full px-4" disabled={blocked} title={title} onClick={() => void submit()}>
          {label}{count > 1 && action === "storyboard" && (!existing || stale) && ` · ${t(unit, { count })}`}
        </Button>
        {estimateFailure}
      </div>, preview)}
  </>;
}
