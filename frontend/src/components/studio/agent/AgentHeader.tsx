import { useEffect, useRef, useState } from "react";
import { MessageSquare, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { API } from "@/api";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { formatUsageAmount } from "@/components/studio/shared/usage-cost";
import { useAssistantStore } from "@/stores/assistant-store";
import type { ContentBlock } from "@/types";
import { EditableTitle } from "../shared/EditableTitle";
import { useStudio, useStudioAgent } from "../studio-context";
import { deriveDescription, SubagentCancel, SubagentTarget } from "./AgentSubagentView";
import { NEW_SESSION } from "./useStudioSessionRoute";
import { sessionTitle } from "./model/session-title";

function ContextUsage() {
  const { t } = useTranslation("dashboard");
  const usage = useAssistantStore(s => s.contextUsage);
  const id = useAssistantStore(s => s.currentSessionId);
  const [open, setOpen] = useState(false);
  const [cost, setCost] = useState("");
  useEffect(() => {
    if (!open || !id) return;
    const controller = new AbortController();
    API.getUsageSession(id, { signal: controller.signal }).then(({ items }) => {
      if (controller.signal.aborted) return;
      const totals = new Map<string, number>();
      let subscriptions = 0;
      let unknown = 0;
      for (const item of items) {
        if (item.billing_mode === "subscription") subscriptions++;
        else if (item.cost_amount == null) unknown++;
        else totals.set(item.currency, (totals.get(item.currency) ?? 0) + item.cost_amount);
      }
      const amounts = Array.from(totals, ([currency, amount]) => formatUsageAmount(currency, amount));
      if (subscriptions) amounts.push(t("usage_cost_subscription_calls", { count: subscriptions }));
      if (unknown) amounts.push(t("usage_kpi_unpriced_count", { count: unknown }));
      setCost(amounts.join(" · ") || "—");
    }).catch(() => { if (!controller.signal.aborted) setCost("—"); });
    return () => controller.abort();
  }, [open, id, t]);

  if (usage?.percentage == null || usage.percentage < 70 || !usage.max_tokens) return null;
  const percent = Math.min(100, Math.round(usage.percentage));
  const label = t("agent_context_window_aria", {
    usedPercent: percent, used: usage.used_tokens.toLocaleString(), total: usage.max_tokens.toLocaleString(),
  });
  return (
    <Tooltip onOpenChange={next => { setOpen(next); if (!next) setCost(""); }}>
      <TooltipTrigger render={<Button variant="ghost" size="xs" aria-label={label}
        className={cn("rounded-full tabular-nums", percent >= 90 ? "bg-destructive/10 text-destructive" : "bg-warn/10 text-warn")} />}>
        {t("agent_context_usage", { percent })}
      </TooltipTrigger>
      <TooltipContent side="bottom" align="end">
        <div className="space-y-1">
          <p>{label}</p>
          <p className="tabular-nums">{t("usage_kpi_cost")} {cost || "—"}</p>
        </div>
      </TooltipContent>
    </Tooltip>
  );
}

export function AgentHeader({ child, onBack, onClose }: {
  child: ContentBlock | null; onBack: () => void; onClose: () => void;
}) {
  const { location } = useStudio();
  const { renameSession } = useStudioAgent();
  const { t } = useTranslation("dashboard");
  const session = useAssistantStore(s => s.sessions.find(row => row.id === location.session));
  const status = useAssistantStore(s => {
    if (s.pendingQuestion || s.pendingApprovals.length || session?.activity === "waiting") return "attention";
    const current = session?.activity ?? s.sessionStatus;
    if (current === "running") return "running";
    if (session?.last_outcome === "error" || current === "error") return "error";
    return null;
  });
  const title = child ? deriveDescription(child) || t("subagent_card_label")
    : location.session === NEW_SESSION ? t("studio_session_new") : session ? sessionTitle(session, t) : t("studio_session_untitled");
  const badgeClass = cn("flex shrink-0 items-center gap-1 rounded-full px-2 py-1 text-xs font-medium",
    status === "attention" ? "bg-warn/14 text-warn" : status === "error" ? "bg-destructive/10 text-destructive" : "bg-primary/10 text-primary");
  const badge = status && <><span aria-hidden className="size-1.5 rounded-full bg-current" />{t(`studio_session_status_${status}`)}</>;
  const heading = useRef<HTMLHeadingElement>(null);
  const [deepLink] = useState(!!location.approvalId);
  useEffect(() => { if (!deepLink) heading.current?.focus({ preventScroll: true }); }, [deepLink]);
  return (
    <header className="flex h-12 min-w-0 shrink-0 items-center gap-1 px-3 max-md:px-2">
      <MessageSquare aria-hidden className="mr-1 size-4 shrink-0 text-muted-foreground" />
      <h2 ref={heading} tabIndex={-1} title={title} aria-label={title} className="min-w-0 flex-1 truncate text-sm font-semibold outline-none">
        {!child && session && location.session !== NEW_SESSION
          ? <EditableTitle key={session.id} value={session.title} heading={title} maxLength={80}
              label={t("studio_edit_session_title")} onSave={async next => !next || renameSession(session.id, next)} />
          : <span className="block truncate">{title}</span>}
        {child && <SubagentTarget block={child} />}
      </h2>
      {child && <SubagentCancel block={child} />}
      {child && status === "attention" && (
        <button type="button" onClick={onBack} title={t("studio_agent_subagent_back")}
          className={cn(badgeClass, "cursor-pointer hover:underline focus-visible:outline-2 focus-visible:outline-ring")}>
          {badge}
        </button>
      )}
      {!child && badge && <span role="status" className={badgeClass}>{badge}</span>}
      {!child && <ContextUsage key={location.session} />}
      <Button variant="ghost" size="icon-sm" className="max-md:size-10" aria-label={t("studio_agent_close")} onClick={onClose}><X aria-hidden /></Button>
    </header>
  );
}
