import i18n from "@/i18n";
import type { EstimateState } from "@/hooks/useGenerationEstimate";
import type { GenerationEstimate, GenerationMember } from "@/types";
import { costEntries, formatCost } from "@/utils/providers/cost-format";

/**
 * 付费按钮和批量栏共用的估算文案。金额只取响应的合计（联合图按调用计价，不能逐行相加）；
 * 未知价照常显示，不阻止操作。
 */
export function estimateTotalText(state: EstimateState | null): string {
  if (state?.status === "loading") return i18n.t("dashboard:agent_approval_estimate_loading");
  if (state?.status !== "ready") return i18n.t("dashboard:agent_approval_estimate_unknown");
  const estimate: GenerationEstimate = state.estimate;
  if (estimate.estimated_cost && Object.keys(estimate.estimated_cost).length > 0) {
    const cost = formatCost(estimate.estimated_cost);
    return estimate.unpriced_count > 0
      ? i18n.t("dashboard:agent_approval_estimate_partial", { cost, count: estimate.unpriced_count })
      : cost;
  }
  if (estimate.targets.length === 0) {
    const pendingTier = estimate.skipped.some((item) => item.request_duration_seconds);
    return i18n.t(pendingTier ? "dashboard:review_status_pending" : "dashboard:agent_approval_estimate_nothing");
  }
  return estimate.targets.every((item) => item.billing_mode === "subscription")
    ? i18n.t("workflow:tier_subscription")
    : i18n.t("dashboard:agent_approval_estimate_unknown");
}

/** 按钮仅显示完整的本次合计，避免把部分报价当成总价。 */
export function estimateButtonCostText(state: EstimateState | null): string | null {
  if (state?.status !== "ready") return null;
  const { targets, estimated_cost, unpriced_count } = state.estimate;
  if (!targets.length || unpriced_count || !estimated_cost || !costEntries(estimated_cost).length) return null;
  return formatCost(estimated_cost);
}

/** 时长待确认时，单镜报价还未计入本次合计。 */
export function quotedCostText(item: GenerationEstimate["targets"][number]) {
  if (item.billing_mode === "subscription") return i18n.t("workflow:tier_subscription");
  return item.estimated_cost
    ? i18n.t("workflow:tier_cost", { cost: formatCost(item.estimated_cost) })
    : i18n.t("dashboard:agent_approval_estimate_unknown");
}

/** 估算跳过原因里已有四语文案的问题码（设定图批量、资产页、默认模型设置共用的说法）。 */
const SKIP_REASON_KEYS: Record<string, string> = {
  external_image_supply_unavailable: "errors:external_image_supply_unavailable",
  asset_resource_busy: "errors:asset_resource_busy",
  tts_not_applicable: "dashboard:narration_no_text",
  generating: "dashboard:storyboard_batch_skip.generating",
  unsplit: "dashboard:storyboard_batch_skip.unsplit",
  unsaved: "dashboard:storyboard_batch_skip.unsaved",
  video_duration_not_supported: "dashboard:storyboard_batch_skip.video_duration_not_supported",
  image_reference_images_exceeded: "dashboard:storyboard_batch_skip.image_reference_images_exceeded",
  reuse: "dashboard:agent_approval_target_reuse",
  no_longer_missing: "dashboard:export_skip_resolved",
  asset_description_required: "assets:sheet_description_required",
  derivative_description_required: "assets:sheet_description_required",
  derivative_owner_sheet_missing: "assets:derivative_owner_sheet_required",
  image_default_model_not_set: "dashboard:image_default_model_not_set",
  already_final: "dashboard:video_upgrade_skip_already_final",
  no_video: "dashboard:video_upgrade_skip_no_video",
  already_upgraded: "dashboard:video_upgrade_skip_already_upgraded",
  not_draft: "errors:not_draft",
  draft_ref_missing: "errors:draft_ref_missing",
  draft_invalidated: "errors:draft_invalidated",
  draft_expired: "errors:draft_expired",
  draft_upgrade_unsupported: "errors:draft_upgrade_unsupported",
  draft_provider_mismatch: "errors:draft_provider_mismatch",
  draft_endpoint_mismatch: "errors:draft_endpoint_mismatch",
  draft_model_mismatch: "errors:draft_model_mismatch",
  draft_base_url_mismatch: "errors:draft_base_url_mismatch",
  draft_credential_mismatch: "errors:draft_credential_mismatch",
  draft_resolution_unsupported: "errors:draft_resolution_unsupported",
  video_draft_unsupported: "errors:video_draft_unsupported",
  video_draft_resolution_unsupported: "errors:video_draft_resolution_unsupported",
};

export type SkipReason = Pick<GenerationEstimate["skipped"][number], "reason" | "params">;

// 旧版估算或回执可能只有问题码，缺少插值字段时显示同一问题的简短提示。
const DETAIL_FIELDS: Record<string, string[]> = {
  video_reference_images_exceeded: ["model", "limit", "count", "names"],
  video_reference_images_unreadable: ["model", "names"],
  model_not_selected: ["provider"],
};

export function skipReasonText({ reason, params }: SkipReason, fallback = "workflow:problem_fallback_unknown"): string {
  const fields = DETAIL_FIELDS[reason];
  if (fields && params && fields.every((field) => params[field] != null)) {
    return i18n.t(`errors:${reason}`, { replace: params });
  }
  const key = SKIP_REASON_KEYS[reason] ?? `workflow:problem_${reason}`;
  return i18n.t(key, { defaultValue: i18n.t(fallback) });
}

/** 视频也使用待填写码。只有分镜图请求能确认缺的是图像提示词，联合图还可能被同组其他镜头阻塞。 */
export function shotSkipReasonText(
  item: SkipReason,
  action: "storyboard" | "video" | "video_upgrade" | "narration",
  grid = false,
): string {
  if (action === "narration") {
    if (item.reason === "reuse") return i18n.t("dashboard:narration_reuse");
    if (item.reason === "unsaved") return i18n.t("dashboard:narration_unsaved");
  }
  if (action === "storyboard" && item.reason === "script_prompt_pending") {
    return i18n.t(grid ? "dashboard:storyboard_batch_skip.grid_missing_prompt" : "dashboard:storyboard_batch_skip.missing_prompt");
  }
  return skipReasonText(item);
}

/** 逐目标回执：只有带真实任务号的 submitted / existing 才算任务，冲突与无任务号的项不算本次新建。 */
export function memberReceiptText(member: GenerationMember, reason: (item: SkipReason) => string = skipReasonText): string {
  if (member.receipt === "conflict") return i18n.t("dashboard:candidate_conflict");
  if (member.receipt === "existing" && member.task_id) return i18n.t("assets:sheet_existing");
  if (member.receipt === "submitted" && member.task_id) return i18n.t("assets:sheet_queued");
  const status = member.problem?.params?.clip_status;
  if (status === "video_short" || status === "video_unreadable" || status === "range_unknown" || status === "unit_deleted" || status === "outside_timeline") {
    return i18n.t("assets:sheet_not_submitted") + " · " + i18n.t(`dashboard:edit_clip_status_${status}`);
  }
  return member.problem ? reason({ reason: member.problem.code, params: member.problem.params }) : i18n.t("assets:sheet_not_submitted");
}
