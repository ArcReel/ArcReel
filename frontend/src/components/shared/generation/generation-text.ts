import i18n from "@/i18n";
import { SKIP_REASON_KEYS, type EstimateState } from "@/hooks/useGenerationEstimate";
import type { GenerationEstimate, GenerationMember } from "@/types";
import { formatCost } from "@/utils/providers/cost-format";

/**
 * 付费按钮、批量栏与审批卡共用的估算文案。金额只取响应的合计（联合图按调用计价，不能逐行相加）；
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

/** 时长待确认时，单镜报价还未计入本次合计。 */
export function quotedCostText(item: GenerationEstimate["skipped"][number]) {
  if (item.billing_mode === "subscription") return i18n.t("workflow:tier_subscription");
  return item.estimated_cost
    ? i18n.t("workflow:tier_cost", { cost: formatCost(item.estimated_cost) })
    : i18n.t("dashboard:agent_approval_estimate_unknown");
}

/** 跳过原因：有现成文案的直接复用，其余走工作流问题文案，真正未知才落兜底。 */
export function skipReasonText(reason: string, fallback = "workflow:problem_fallback_unknown"): string {
  const key = SKIP_REASON_KEYS[reason];
  return key
    ? i18n.t(key)
    : i18n.t(`workflow:problem_${reason}`, { defaultValue: i18n.t(fallback) });
}

/** 视频也使用待填写码。只有分镜图请求能确认缺的是图像提示词，联合图还可能被同组其他镜头阻塞。 */
export function shotSkipReasonText(reason: string, action: "storyboard" | "video", grid = false): string {
  if (action === "storyboard" && reason === "script_prompt_pending") {
    return i18n.t(grid ? "dashboard:storyboard_batch_skip.grid_missing_prompt" : "dashboard:storyboard_batch_skip.missing_prompt");
  }
  return skipReasonText(reason);
}

/** 逐目标回执：只有带真实任务号的 submitted / existing 才算任务，冲突与无任务号的项不算本次新建。 */
export function memberReceiptText(member: GenerationMember, reason: (code: string) => string = skipReasonText): string {
  if (member.receipt === "conflict") return i18n.t("workflow:problem_generation_active_task_conflict");
  if (member.receipt === "existing" && member.task_id) return i18n.t("assets:sheet_existing");
  if (member.receipt === "submitted" && member.task_id) return i18n.t("assets:sheet_queued");
  const status = member.problem?.params?.clip_status;
  if (status === "video_short" || status === "video_unreadable" || status === "range_unknown" || status === "unit_deleted" || status === "outside_timeline") {
    return i18n.t("assets:sheet_not_submitted") + " · " + i18n.t(`dashboard:edit_clip_status_${status}`);
  }
  return member.problem ? reason(member.problem.code) : i18n.t("assets:sheet_not_submitted");
}
