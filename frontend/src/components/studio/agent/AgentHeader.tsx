import { useEffect, useRef, useState } from "react";
import { ArrowLeft, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { API } from "@/api";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { formatUsageAmount } from "@/components/usage/usage-cost";
import { useAssistantStore } from "@/stores/assistant-store";
import type { ContentBlock } from "@/types";
import { useStudio } from "../studio-context";
import { deriveDescription } from "./AgentSubagentView";
import { formatCompactTokens } from "./model/context-usage-format";
import { NEW_SESSION } from "./useStudioSessionRoute";
import { sessionTitle } from "./model/session-title";

function ContextRing() {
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

  if (!id && !usage) return null;
  const used = usage ? formatCompactTokens(usage.used_tokens) : "—";
  const total = usage?.max_tokens ? formatCompactTokens(usage.max_tokens) : null;
  const percent = total && usage?.percentage != null ? Math.round(Math.min(100, Math.max(0, usage.percentage))) : null;
  const label = percent == null ? t("agent_context_window_aria_unknown", { used })
    : t("agent_context_window_aria", { usedPercent: percent, used, total });
  return (
    <Tooltip onOpenChange={next => { setOpen(next); if (!next) setCost(""); }}>
      <TooltipTrigger render={<Button variant="ghost" size="icon-sm" aria-label={label} />}>
        <span aria-hidden className={cn("grid size-4 place-items-center rounded-full",
          percent == null ? "text-muted-foreground" : percent >= 90 ? "text-destructive" : percent >= 70 ? "text-warn" : "text-primary")}
          style={{ background: `conic-gradient(currentColor ${percent ?? 0}%, var(--sg-press) 0)` }}>
          <span className="size-2.5 rounded-full bg-(--sg-island)" />
        </span>
      </TooltipTrigger>
      <TooltipContent side="bottom" align="end">
        <div className="space-y-1">
          <p>{label}</p>
          {percent == null && <p>{t("agent_context_window_limit_unknown")}</p>}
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
  const { t } = useTranslation("dashboard");
  const session = useAssistantStore(s => s.sessions.find(row => row.id === location.session));
  const status = useAssistantStore(s => s.pendingQuestion || s.pendingApprovals.length ? "attention" : s.sessionStatus);
  const title = child ? deriveDescription(child) || t("subagent_card_label")
    : location.session === NEW_SESSION ? t("studio_session_new") : session ? sessionTitle(session, t) : t("studio_session_untitled");
  const heading = useRef<HTMLHeadingElement>(null);
  const back = useRef<HTMLButtonElement>(null);
  const [deepLink] = useState(!!location.approvalId);
  useEffect(() => { if (!deepLink) heading.current?.focus({ preventScroll: true }); }, [deepLink]);
  const childId = child?.id;
  useEffect(() => { if (childId) back.current?.focus(); }, [childId]);
  return (
    <header className="flex h-12 shrink-0 items-center gap-1 px-3">
      {child && <Button ref={back} variant="ghost" size="icon-sm" aria-label={t("studio_agent_subagent_back")} onClick={onBack}>
        <ArrowLeft aria-hidden />
      </Button>}
      <h2 ref={heading} tabIndex={-1} title={title} className="min-w-0 flex-1 truncate text-sm font-semibold outline-none">{title}</h2>
      {status && !child && <span role="status" className={cn("flex items-center gap-1 rounded-full bg-muted px-2 py-1 text-xs",
        status === "attention" ? "text-warn" : status === "error" ? "text-destructive" : status === "running" ? "text-primary" : "text-muted-foreground")}>
        <span aria-hidden className="size-1.5 rounded-full bg-current" />{t(`studio_session_status_${status}`)}
      </span>}
      {!child && <ContextRing key={location.session} />}
      <Button variant="ghost" size="icon-sm" aria-label={t("studio_agent_close")} onClick={onClose}><X aria-hidden /></Button>
    </header>
  );
}
