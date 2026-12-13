import { useEffect, useState, type Ref } from "react";
import { Crosshair, FileEdit, FileSearch, Loader2, ShieldAlert, Sparkles, Terminal, Trash2, Wrench } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { API } from "@/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useDebouncedValue } from "@/hooks/useDebouncedValue";
import { useProjectsStore } from "@/stores/projects-store";
import { GENERATION_ASSET_TYPES } from "@/types";
import type {
  ApprovalCategory,
  ApprovalDecision,
  FocusTarget,
  GenerationEstimate,
  GenerationEstimateRequest,
  PendingApproval,
} from "@/types";
import { formatCost } from "@/utils/providers/cost-format";
import { reportNonAbortError } from "@/utils/async";
import { useToolLabel } from "./chat/WorkRow";

interface AgentApprovalCardProps {
  ref?: Ref<HTMLElement>;
  pendingApproval: PendingApproval;
  /** 由审批深链定位而来：卡片高亮并取得焦点。 */
  located?: boolean;
  /** 同一会话里排在后面的待审批数量。 */
  queued?: number;
  responding: boolean;
  error?: string | null;
  onRespond: (approvalId: string, decision: ApprovalDecision, feedback?: string | null) => void;
  onLocate?: (target: FocusTarget) => void;
}

function CategoryIcon({ category }: { category: ApprovalCategory }) {
  switch (category) {
    case "command":
      return <Terminal className="size-4 shrink-0 text-warn" aria-hidden />;
    case "file_read":
    case "read_only":
      return <FileSearch className="size-4 shrink-0 text-primary" aria-hidden />;
    case "file_write":
    case "edit":
      return <FileEdit className="size-4 shrink-0 text-warn" aria-hidden />;
    case "generate":
      return <Sparkles className="size-4 shrink-0 text-warn" aria-hidden />;
    case "destructive":
      return <Trash2 className="size-4 shrink-0 text-destructive" aria-hidden />;
    case "mcp_elicitation":
      return <Wrench className="size-4 shrink-0 text-primary" aria-hidden />;
    default:
      return <ShieldAlert className="size-4 shrink-0 text-warn" aria-hidden />;
  }
}

function assetFocus(unitId: string) {
  const [type, ...parts] = unitId.split("/");
  const assetType = GENERATION_ASSET_TYPES.find((value) => value === type);
  const assetId = parts.join("/");
  return assetType && assetId ? { kind: "asset" as const, asset_type: assetType, asset_id: assetId } : null;
}

/** 估算跳过原因里已有四语文案的问题码（设定图批量、资产页、默认模型设置共用的说法）。 */
const SKIP_REASON_KEYS: Record<string, string> = {
  generating: "dashboard:storyboard_batch_skip.generating",
  reuse: "dashboard:agent_approval_target_reuse",
  asset_description_required: "assets:sheet_description_required",
  derivative_description_required: "assets:sheet_description_required",
  derivative_owner_sheet_missing: "assets:derivative_owner_sheet_required",
  image_default_model_not_set: "dashboard:image_default_model_not_set",
};

/** 卡片对象只来自这次调用的参数：镜头需要所属集，设定图 ID 形如 character/小林 或 character/小林/雨夜。 */
function targetFocus(request: GenerationEstimateRequest, unitId: string): FocusTarget | null {
  if (request.action === "asset") return assetFocus(unitId);
  return request.episode_id ? { kind: "shot", episode_id: request.episode_id, shot_id: unitId } : null;
}

type EstimateState = { status: "loading" } | { status: "ready"; estimate: GenerationEstimate } | { status: "failed" };

/** 与付费按钮、批量清单共用 POST generation/estimate；价格未知照常显示，不阻止批准。 */
function useApprovalEstimate(request: GenerationEstimateRequest | null | undefined): EstimateState | null {
  const project = useProjectsStore((s) => s.currentProjectName);
  // 工作区更新时立即撤下旧估算，连续写入合并后再按原审批范围重算。
  const revision = useProjectsStore((s) => (project && request ? (s.projectSnapshotRevisions[project] ?? 0) : null));
  const settledRevision = useDebouncedValue(revision);
  const [entry, setEntry] = useState<{ key: string; state: EstimateState } | null>(null);
  const key = `${project}::${revision}::${JSON.stringify(request)}`;
  useEffect(() => {
    if (!project || !request || revision !== settledRevision) return;
    const controller = new AbortController();
    API.estimateGeneration(project, request, { signal: controller.signal })
      .then((estimate) => {
        if (!controller.signal.aborted) setEntry({ key, state: { status: "ready", estimate } });
      })
      .catch((error: unknown) => {
        reportNonAbortError("approval-card:estimate", error, controller.signal);
        if (!controller.signal.aborted) setEntry({ key, state: { status: "failed" } });
      });
    return () => controller.abort();
  }, [key, request, project, revision, settledRevision]);
  if (!project || !request) return null;
  return entry?.key === key ? entry.state : { status: "loading" };
}

function GenerationScope({
  request,
  state,
  onLocate,
}: {
  request: GenerationEstimateRequest;
  state: EstimateState | null;
  onLocate?: (target: FocusTarget) => void;
}) {
  const { t } = useTranslation(["dashboard", "workflow", "assets"]);
  const estimate = state?.status === "ready" ? state.estimate : null;
  const known = estimate?.estimated_cost && Object.keys(estimate.estimated_cost).length > 0;
  const pendingTier = estimate?.skipped.some((item) => item.request_duration_seconds);
  const price =
    state?.status === "loading"
      ? t("agent_approval_estimate_loading")
      : !estimate
        ? t("agent_approval_estimate_unknown")
        : known
          ? estimate.unpriced_count > 0
            ? t("agent_approval_estimate_partial", {
                cost: formatCost(estimate.estimated_cost ?? undefined),
                count: estimate.unpriced_count,
              })
            : formatCost(estimate.estimated_cost ?? undefined)
          : estimate.targets.length === 0
            ? t(pendingTier ? "review_status_pending" : "agent_approval_estimate_nothing")
            : t("agent_approval_estimate_unknown");
  const units = estimate
    ? [
        ...estimate.targets.map((item) => ({ id: item.unit_id, reason: null as string | null })),
        ...estimate.skipped.map((item) => ({ id: item.unit_id, reason: item.reason })),
      ]
    : (request.unit_ids ?? []).map((id) => ({ id, reason: null as string | null }));
  // 设定图 ID（character/小林）不直接示人，显示为「角色「小林」」；镜头 ID 原样显示。
  const label = (id: string) => {
    const asset = request.action === "asset" && assetFocus(id);
    return asset
      ? t("dashboard:studio_agent_ref_asset", { type: t(`dashboard:studio_agent_ref_type_${asset.asset_type}`), id: asset.asset_id })
      : id;
  };
  // 跳过原因：有现成文案的直接复用，其余走工作流问题文案，真正未知才落兜底；已删除的对象只在芯片上标注。
  const skipReasons = (estimate?.skipped ?? []).flatMap((item) => {
    const { unit_id: id, reason } = item;
    if (reason.endsWith("_not_found")) return [];
    if (item.request_duration_seconds) {
      const cost = item.billing_mode === "subscription"
        ? t("workflow:tier_subscription")
        : item.estimated_cost
          ? t("workflow:tier_cost", { cost: formatCost(item.estimated_cost) })
          : t("agent_approval_estimate_unknown");
      const text = t("agent_approval_confirm_duration", { seconds: item.request_duration_seconds, cost });
      return [{ id: label(id), text }];
    }
    const key = SKIP_REASON_KEYS[reason];
    const text = key ? t(key) : t(`workflow:problem_${reason}`, { defaultValue: t("workflow:problem_fallback_unknown") });
    return [{ id: label(id), text }];
  });

  return (
    <div data-testid="agent-approval-estimate" className="flex flex-col gap-1.5 rounded-md border border-border bg-muted/40 p-2 text-xs">
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5">
        <span className="text-muted-foreground">
          {estimate
            ? t("agent_approval_estimate_targets", { count: estimate.targets.length })
            : t(`agent_approval_scope_${request.scope}`)}
        </span>
        <span className="font-medium text-foreground tabular-nums">{price}</span>
      </div>
      {units.length > 0 && (
        // 全项目批量可能有几十个对象：明细在卡内滚动，金额与审批按钮始终留在可见处。
        <div className="relative flex max-h-48 min-w-0 flex-col gap-1.5 overflow-y-auto overscroll-contain">
          <ul className="flex min-w-0 flex-wrap gap-1" aria-label={t("agent_approval_targets_label")}>
            {units.map(({ id, reason }) => {
              const missing = reason?.endsWith("_not_found") ?? false;
              const focus = missing ? null : targetFocus(request, id);
              const note = missing ? t("agent_approval_target_missing") : reason ? t("agent_approval_target_skipped") : null;
              return (
                <li key={id} className="min-w-0 max-w-full">
                  {focus && onLocate ? (
                    <Button
                      type="button"
                      size="xs"
                      variant="outline"
                      className="h-auto max-w-full whitespace-normal text-left break-all"
                      onClick={() => onLocate(focus)}
                      aria-label={t("agent_approval_locate", { id: label(id) })}
                    >
                      <Crosshair aria-hidden data-icon="inline-start" />
                      {label(id)}
                      {note ? <span className="text-muted-foreground">· {note}</span> : null}
                    </Button>
                  ) : (
                    <span
                      className={cn(
                        "inline-flex min-h-6 max-w-full items-center gap-1 rounded-md border border-border px-2 break-all",
                        missing && "border-dashed text-muted-foreground line-through",
                      )}
                    >
                      {label(id)}
                      {note ? <span className="no-underline">· {note}</span> : null}
                    </span>
                  )}
                </li>
              );
            })}
          </ul>
          {skipReasons.length > 0 && (
            <ul className="flex flex-col gap-0.5 text-muted-foreground">
              {skipReasons.map(({ id, text }) => (
                <li key={id} className="break-all">{t("agent_approval_skip_reason", { id, reason: text })}</li>
              ))}
            </ul>
          )}
        </div>
      )}
      <span className="text-muted-foreground">{t("agent_approval_estimate_note")}</span>
    </div>
  );
}

export function AgentApprovalCard({
  ref,
  pendingApproval,
  located = false,
  queued = 0,
  responding,
  error,
  onRespond,
  onLocate,
}: AgentApprovalCardProps) {
  const { t } = useTranslation("dashboard");
  const [feedbackOpen, setFeedbackOpen] = useState(false);
  const [feedback, setFeedback] = useState("");
  const label = useToolLabel(pendingApproval.tool_name, pendingApproval.tool_input);
  const estimateRequest = pendingApproval.category === "generate" ? pendingApproval.estimate_request : null;
  const estimate = useApprovalEstimate(estimateRequest);

  const previewText = (() => {
    const input = pendingApproval.tool_input;
    if (!input || Object.keys(input).length === 0) return null;
    if (typeof input.command === "string" && input.command.trim()) return input.command.trim();
    if (typeof input.file_path === "string" && input.file_path.trim()) return input.file_path.trim();
    if (typeof input.path === "string" && input.path.trim()) return input.path.trim();
    try {
      return JSON.stringify(input, null, 2);
    } catch {
      return null;
    }
  })();

  const submit = (decision: ApprovalDecision, text?: string) => {
    if (responding) return;
    onRespond(pendingApproval.approval_id, decision, text);
  };

  return (
    <section
      ref={ref}
      tabIndex={-1}
      aria-label={t("agent_approval_title")}
      data-testid="agent-approval-card"
      data-approval-id={pendingApproval.approval_id}
      data-located={located ? "true" : undefined}
      className={cn(
        "flex shrink-0 flex-col gap-3 border-t border-warn/40 bg-card p-3 outline-none",
        located && "ring-2 ring-inset ring-primary",
      )}
    >
      <div className="flex items-start gap-2.5">
        <CategoryIcon category={pendingApproval.category} />
        <div className="flex min-w-0 flex-1 flex-col gap-1.5">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
            <span className="text-xs font-semibold text-foreground">
              {t(`agent_approval_category_${pendingApproval.category}`)}
            </span>
            <span className="text-xs text-foreground">{label.name}</span>
            {label.summary && <span className="min-w-0 truncate text-xs text-muted-foreground">{label.summary}</span>}
            {queued > 0 && (
              <span className="ml-auto text-xs text-muted-foreground">{t("agent_approval_queued", { count: queued })}</span>
            )}
          </div>
          {pendingApproval.delegated_session_id && (
            <p className="text-xs text-muted-foreground">{t("agent_approval_from_subagent")}</p>
          )}
          {pendingApproval.decision_reason && (
            <p className="text-xs text-muted-foreground">{pendingApproval.decision_reason}</p>
          )}
          {pendingApproval.blocked_path && (
            <p className="font-mono text-xs wrap-anywhere text-muted-foreground">{pendingApproval.blocked_path}</p>
          )}
          {pendingApproval.category === "generate" && !estimateRequest && (
            <span data-testid="agent-approval-estimate" className="text-xs font-medium">{t("agent_approval_estimate_unknown")}</span>
          )}
          {estimateRequest ? (
            <GenerationScope request={estimateRequest} state={estimate} onLocate={onLocate} />
          ) : (
            previewText && (
              <details className="text-xs">
                <summary className="cursor-pointer text-muted-foreground">{t("agent_approval_details")}</summary>
                <pre className="relative mt-1 max-h-32 overflow-y-auto rounded-md border border-border bg-muted/50 p-2 font-mono whitespace-pre-wrap wrap-anywhere text-foreground">
                  {previewText}
                </pre>
              </details>
            )
          )}
        </div>
      </div>

      {error && (
        <p role="alert" className="text-xs text-destructive">
          {error}
        </p>
      )}

      {feedbackOpen && (
        <div className="flex items-center gap-2">
          <Input
            value={feedback}
            onChange={(event) => setFeedback(event.target.value)}
            placeholder={t("agent_approval_feedback_placeholder")}
            disabled={responding}
            aria-label={t("agent_approval_feedback_placeholder")}
            className="h-8 flex-1"
          />
          <Button
            type="button"
            size="xs"
            variant="destructive"
            disabled={responding || !feedback.trim()}
            onClick={() => submit("deny_with_feedback", feedback.trim())}
            data-testid="agent-approval-deny-feedback-submit"
          >
            {t("agent_approval_send_feedback")}
          </Button>
        </div>
      )}

      <div className="flex flex-wrap items-center gap-1.5">
        <Button
          type="button"
          size="xs"
          disabled={responding}
          onClick={() => submit("allow_once")}
          data-testid="agent-approval-allow-once"
        >
          {responding && <Loader2 className="animate-spin" aria-hidden />}
          {t("agent_approval_allow_once")}
        </Button>
        <Button
          type="button"
          size="xs"
          variant="secondary"
          disabled={responding}
          onClick={() => submit("allow_session")}
          data-testid="agent-approval-allow-session"
        >
          {t("agent_approval_allow_session")}
        </Button>
        <Button
          type="button"
          size="xs"
          variant="outline"
          disabled={responding}
          onClick={() => setFeedbackOpen((open) => !open)}
          data-testid="agent-approval-deny-feedback-toggle"
        >
          {t("agent_approval_deny_with_feedback")}
        </Button>
        <Button
          type="button"
          size="xs"
          variant="destructive"
          disabled={responding}
          onClick={() => submit("deny")}
          data-testid="agent-approval-deny"
        >
          {t("agent_approval_deny")}
        </Button>
      </div>
    </section>
  );
}
