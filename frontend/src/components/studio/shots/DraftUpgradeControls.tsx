import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { enqueueGeneration } from "@/actions/generation";
import { Button } from "@/components/ui/button";
import { estimateButtonCostText, memberReceiptText, shotSkipReasonText, skipReasonText } from "@/components/shared/generation/generation-text";
import { useAppStore } from "@/stores/app-store";
import { isResourceBusy, useActiveResourceIds } from "@/stores/tasks-store";
import type { GenerationEstimate, GenerationEstimateRequest, ShotArtifactStatus } from "@/types";
import { errMsg } from "@/utils/async";
import { formatDraftRemaining, isDraftUpgradable } from "../shared/DraftBadge";
import { useStudio } from "../studio-context";
import { ShotEstimateFailure, ShotSubmitButton, useShotEstimate } from "./ShotEstimate";

// 估算解析当前版本，提交时沿用报价的来源，避免切换版本后升级到另一版。
export function quotedUpgradeSources(targets: GenerationEstimate["targets"]) {
  const versions = Object.fromEntries(targets.flatMap(({ unit_id, source_version }) =>
    source_version == null ? [] : [[unit_id, source_version] as const]));
  return Object.keys(versions).length ? { source_versions: versions } : {};
}

export type VideoDockIntent = "upgrade" | "draft" | "final";

export function VideoIntentControl({ value, onChange, draft, upgrade, dirty, full }: {
  value: VideoDockIntent; onChange: (intent: VideoDockIntent) => void;
  draft?: string; upgrade?: boolean; dirty?: boolean; full?: boolean;
}) {
  const { t } = useTranslation("dashboard");
  return <SegmentedControl<VideoDockIntent> variant="square" label={t("video_output_label")}
    className={full ? "shot-seg w-full [&>button]:min-w-0 [&>button]:flex-1 [&>button]:px-1 [&>button]:text-xs [&>button]:whitespace-normal" : "shot-seg"}
    value={value} onChange={onChange} options={upgrade ? [
      { value: "upgrade", label: t("video_intent_upgrade"), disabled: dirty, title: dirty ? t("video_draft_save_first") : undefined },
      { value: "draft", label: t("shots_video_draft_new"), disabled: !draft },
      { value: "final", label: t("shots_video_final_new") },
    ] : [
      { value: "draft", label: draft ? t("video_stage_mode_draft_res", { resolution: draft }) : t("video_stage_mode_draft") },
      { value: "final", label: t("video_stage_mode_final") },
    ]} />;
}

export function UpgradeResolutionSelect({ resolutions, value, onChange, disabled, batch }: {
  resolutions: string[]; value: string; onChange: (next: string) => void; disabled: boolean; batch?: boolean;
}) {
  const { t } = useTranslation("dashboard");
  const resolution = value.replace(/k$/, "K");
  if (resolutions.length === 1) return <span className="rounded-full border bg-muted px-2 py-0.5 text-xs text-muted-foreground">
    {batch ? t("shots_batch_output_final", { resolution }) : resolution}
  </span>;
  return <SegmentedControl label={t("video_draft_upgrade_resolution")} value={value} onChange={onChange}
    className="shot-seg shrink-0 tabular-nums" variant="square"
    options={[...resolutions].sort((a, b) => Number(/k$/i.test(a)) - Number(/k$/i.test(b)))
      .map(res => ({ value: res, label: res.replace(/k$/, "K"), disabled }))} />;
}

export function DraftUpgradeDock({ resource, id, status, disabled }: {
  resource: "video" | "reference_video";
  id: string;
  status: ShotArtifactStatus;
  disabled: boolean;
}) {
  const { t } = useTranslation("dashboard");
  const { location: { project, episode } } = useStudio();
  const resolutions = status.current_video_draft_upgrade_resolutions ?? [];
  const [selected, setSelected] = useState("1080p");
  const resolution = resolutions.includes(selected) ? selected : resolutions[0];
  const running = useActiveResourceIds(resource, project).has(id);
  const [busy, setBusy] = useState(false);
  const selection = useMemo<GenerationEstimateRequest | null>(() => {
    if (disabled || episode === null) return null;
    return { scope: "single", action: "video_upgrade", episode_id: episode, unit_ids: [id],
      ...(resolution ? { resolution } : {}) };
  }, [disabled, episode, id, resolution]);
  const { request, state } = useShotEstimate(selection);
  const estimate = state?.status === "ready" ? state.estimate : null;
  const target = estimate?.targets[0];
  const skipped = !target && estimate?.skipped[0];

  const submit = async () => {
    if (!request || !target || busy) return;
    const toast = useAppStore.getState().pushToast;
    if (isResourceBusy(resource, project, id)) {
      toast(t("candidate_conflict"), "info");
      return;
    }
    setBusy(true);
    try {
      const { generation_batch: batch } = await enqueueGeneration(project, { ...request, ...quotedUpgradeSources([target]) });
      const member = batch.members[0];
      const submitted = member?.receipt === "submitted" && !!member.task_id;
      toast(
        `${id} · ${member ? memberReceiptText(member, (reason) => shotSkipReasonText(reason, "video_upgrade")) : skipReasonText({ reason: "reuse" })}`,
        submitted ? "success" : "info",
      );
    } catch (error) {
      toast(errMsg(error), "error");
    } finally {
      setBusy(false);
    }
  };

  const urgent = status.current_video_draft_status === "expiring_soon";
  const expiry = formatDraftRemaining(t, status.current_video_draft_expires_at, null, true);
  const cost = estimateButtonCostText(state);
  return <>
    {urgent && expiry && <p role="status" className="rounded-lg border border-warn/25 bg-warn/10 px-2 py-1.5 text-xs">
      {t("video_draft_upgrade_urgent", { time: expiry.text })}
    </p>}
    <div className="flex min-h-8 items-center justify-between gap-2 text-xs text-muted-foreground">
      {t("video_upgrade_desc")}
      {resolution && <UpgradeResolutionSelect resolutions={resolutions} value={resolution}
        onChange={setSelected} disabled={disabled || running || busy} />}
    </div>
    <ShotSubmitButton className="h-auto min-h-9 w-full flex-wrap gap-1.5 text-[0.8rem] whitespace-normal"
      disabled={disabled || busy || running || !target} onClick={() => void submit()}
      label={running || busy ? t("video_draft_upgrading") : resolution
        ? t("video_draft_upgrade_button_res", { resolution: resolution.replace(/k$/, "K") })
        : t("video_intent_upgrade")}
      cost={running || busy ? null : cost} />
    {!running && state?.status === "failed" && <ShotEstimateFailure failure={state} />}
    {skipped && !running && <p className="text-xs text-muted-foreground wrap-anywhere">{shotSkipReasonText(skipped, "video_upgrade")}</p>}
  </>;
}

export function UpgradeRetryButton({ resource, id, sourceVersion, resolution, disabled }: {
  resource: "video" | "reference_video";
  id: string;
  sourceVersion?: number;
  resolution?: string;
  disabled: boolean;
}) {
  const { t } = useTranslation("dashboard");
  const { location: { project, episode } } = useStudio();
  const running = useActiveResourceIds(resource, project).has(id);
  const [busy, setBusy] = useState(false);
  const selection = useMemo<GenerationEstimateRequest | null>(() => {
    if (disabled || episode === null) return null;
    return {
      scope: "single",
      action: "video_upgrade",
      episode_id: episode,
      unit_ids: [id],
      ...(sourceVersion != null ? { source_versions: { [id]: sourceVersion } } : {}),
      ...(resolution ? { resolution } : {}),
    };
  }, [disabled, episode, id, resolution, sourceVersion]);
  const { request, state } = useShotEstimate(selection);
  const estimate = state?.status === "ready" ? state.estimate : null;
  const target = estimate?.targets[0];
  const cost = estimateButtonCostText(state);

  const submit = async () => {
    if (!request || !target || busy) return;
    const toast = useAppStore.getState().pushToast;
    if (isResourceBusy(resource, project, id)) {
      toast(t("candidate_conflict"), "info");
      return;
    }
    setBusy(true);
    try {
      const { generation_batch: batch } = await enqueueGeneration(project, { ...request, ...quotedUpgradeSources([target]) });
      const member = batch.members[0];
      const submitted = member?.receipt === "submitted" && !!member.task_id;
      toast(
        `${id} · ${member ? memberReceiptText(member, (reason) => shotSkipReasonText(reason, "video_upgrade")) : skipReasonText({ reason: "reuse" })}`,
        submitted ? "success" : "info",
      );
    } catch (error) {
      toast(errMsg(error), "error");
    } finally {
      setBusy(false);
    }
  };

  return <ShotSubmitButton size="sm" disabled={disabled || busy || running || !target}
    onClick={() => void submit()} label={t("common:retry")} cost={running || busy ? null : cost} />;
}

export function DraftRecoveryNotice({ status, onUseFinal }: {
  status: ShotArtifactStatus; onUseFinal?: () => void;
}) {
  const { t } = useTranslation("dashboard");
  const { go, location } = useStudio();
  const reason = status.current_video_draft_status;
  if (status.current_video_role !== "draft" || isDraftUpgradable(reason)) return null;
  const incompatible = reason === "incompatible";
  const expired = reason === "expired";
  return (
    <div role="status" className="flex items-start justify-between gap-2 rounded-lg border border-warn/25 bg-warn/10 px-2 py-1.5 text-xs leading-relaxed">
      <p>
        {incompatible ? t("video_draft_channel_hint")
          : expired ? t("video_draft_expired_hint")
          : reason === "invalidated" ? t("video_draft_invalidated_hint") : t("video_draft_upgrade_unavailable_hint")}
      </p>
      {incompatible ? (
        <Button variant="link" size="xs" className="px-0" onClick={() => go({ ...location, view: "settings", settingsTab: "models" })}>
          {t("video_draft_settings")}
        </Button>
      ) : onUseFinal && (
        <Button variant="link" size="xs" className="px-0" onClick={onUseFinal}>{t("video_draft_use_final")}</Button>
      )}
    </div>
  );
}
