import type { Ref } from "react";
import { Crosshair, FileEdit, FileSearch, Loader2, ShieldAlert, Sparkles, Terminal, Trash2, Wrench } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { useGenerationEstimate, type EstimateState } from "@/hooks/useGenerationEstimate";
import { shotSkipReasonText, skipReasonText } from "@/components/shared/generation/generation-text";
import { Button } from "@/components/ui/button";
import { costEntries, formatCost } from "@/utils/providers/cost-format";
import { GENERATION_ASSET_TYPES } from "@/types";
import type {
  ApprovalCategory,
  ApprovalDecision,
  FocusTarget,
  GenerationEstimateRequest,
  PendingApproval,
} from "@/types";
import { useToolLabel } from "./WorkRow";

interface AgentApprovalCardProps {
  ref?: Ref<HTMLElement>;
  pendingApproval: PendingApproval;
  /** 由审批深链定位而来：卡片高亮并取得焦点。 */
  located?: boolean;
  /** 同一会话里排在后面的待审批数量。 */
  queued?: number;
  responding: boolean;
  error?: string | null;
  onRespond: (approvalId: string, decision: ApprovalDecision) => void;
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

/** 卡片对象只来自这次调用的参数：镜头需要所属集，设定图 ID 形如 character/小林 或 character/小林/雨夜。 */
function targetFocus(request: GenerationEstimateRequest, unitId: string): FocusTarget | null {
  if (request.action === "asset") return assetFocus(unitId);
  return request.episode_id ? { kind: "shot", episode_id: request.episode_id, shot_id: unitId } : null;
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
  const cost = estimate?.estimated_cost;
  const price = cost && costEntries(cost).length ? formatCost(cost) : null;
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
      const quote = item.estimated_cost;
      const seconds = item.request_duration_seconds;
      const text = quote && costEntries(quote).length
        ? t("agent_approval_confirm_duration", { seconds, cost: formatCost(quote) })
        : t("agent_approval_confirm_duration_only", { seconds });
      return [{ id: label(id), text }];
    }
    const text = request.action === "storyboard"
      ? shotSkipReasonText(reason, request.action, request.storyboard_method === "grid")
      : skipReasonText(reason);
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
        {price ? <span className="font-medium text-foreground tabular-nums">
          {estimate?.unpriced_count ? t("agent_approval_priced_only", { cost: price }) : price}
        </span> : (
          <span>{t(state?.status === "loading" ? "agent_approval_estimate_loading" : "agent_approval_estimate_unknown")}</span>
        )}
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
      {price && <span className="text-muted-foreground">{t("agent_approval_estimate_note")}</span>}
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
  const label = useToolLabel(pendingApproval.tool_name, pendingApproval.tool_input);
  const estimateRequest = pendingApproval.category === "generate" ? pendingApproval.estimate_request : null;
  const estimate = useGenerationEstimate(estimateRequest);

  const input = pendingApproval.tool_input ?? {};
  const summary = [input.command, input.file_path, input.path, label.summary, pendingApproval.description, input.message]
    .find((value): value is string => typeof value === "string" && !!value.trim());
  const submit = (decision: ApprovalDecision) => {
    if (!responding) onRespond(pendingApproval.approval_id, decision);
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
        "surface-raised mx-[12px] mb-1 flex max-h-[45%] min-h-0 flex-col gap-2 rounded-xl border border-warn/40 p-3 outline-none",
        located && "ring-2 ring-inset ring-primary",
      )}
    >
      <div className="flex min-h-0 items-start gap-2 overflow-y-auto overscroll-contain">
        <CategoryIcon category={pendingApproval.category} />
        <div className="flex min-w-0 flex-1 flex-col gap-1.5">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
            <h3 className="text-sm font-semibold wrap-anywhere">
              {label.name || t(`agent_approval_category_${pendingApproval.category}`)}
              {summary && summary !== pendingApproval.blocked_path && (
                <span className="font-normal text-muted-foreground"> · {summary}</span>
              )}
            </h3>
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
          {!summary && Object.keys(input).length > 0 && (
            <details className="text-xs">
              <summary className="cursor-pointer">{t("tool_call_input_label")}</summary>
              <pre className="max-h-40 overflow-auto whitespace-pre-wrap wrap-anywhere">{JSON.stringify(input, null, 2)}</pre>
            </details>
          )}
          {estimateRequest ? (
            <GenerationScope request={estimateRequest} state={estimate} onLocate={onLocate} />
          ) : pendingApproval.category === "generate" && (
            <p className="text-xs">{t("agent_approval_estimate_unknown")}</p>
          )}
        </div>
      </div>

      {error && (
        <p role="alert" className="text-xs text-destructive">
          {error}
        </p>
      )}

      <div className="flex shrink-0 flex-wrap items-center justify-end gap-1.5">
        <Button variant="ghost" size="sm" disabled={responding} onClick={() => submit("deny")} data-testid="agent-approval-deny">
          {t("agent_approval_deny")}
        </Button>
        {(pendingApproval.category === "edit" || pendingApproval.category === "file_write") && (
          <Button size="sm" variant="outline" disabled={responding} onClick={() => submit("allow_session")} data-testid="agent-approval-allow-session">
            {t("agent_approval_allow_session")}
          </Button>
        )}
        <Button size="sm" disabled={responding} onClick={() => submit("allow_once")} data-testid="agent-approval-allow-once">
          {responding && <Loader2 className="animate-spin" aria-hidden />}
          {t("agent_approval_allow_once")}
        </Button>
      </div>
    </section>
  );
}
