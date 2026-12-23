import { useEffect, useId, useState } from "react";
import { ArrowUpCircle, Check, ChevronRight, Copy, RotateCcw, Settings, TriangleAlert, Unplug } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Link } from "wouter";

import { settingsSectionPath } from "@/app-routes";
import { Button, buttonVariants } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { useAssistantStore } from "@/stores/assistant-store";
import { useHarnessStatusStore, useHarnessUpdateForEngine } from "@/stores/harness-status-store";
import type { FailureObservation } from "@/types";
import { copyText } from "@/utils/clipboard";

const CONCLUSION_KEYS: Record<FailureObservation["phase"], ReadonlySet<string>> = {
  turn: new Set([
    "authentication_failed",
    "billing_error",
    "rate_limit",
    "invalid_request",
    "server_error",
    "error_max_turns",
    "error_max_budget_usd",
  ]),
  startup: new Set([
    "cli_not_found",
    "cli_version_unknown",
    "cli_connection_failed",
    "subprocess_unsupported",
    "process_failed",
    "startup_timeout",
  ]),
};
const GENERIC_KEY: Record<FailureObservation["phase"], string> = {
  turn: "turn_failed",
  startup: "startup_failed",
};

function failureConclusionKey(failure: FailureObservation): string {
  const key = failure.summary.key;
  return key && CONCLUSION_KEYS[failure.phase].has(key) ? key : GENERIC_KEY[failure.phase];
}

const COPY_RESET_MS = 2000;
const COPY_LABEL = {
  idle: "agent_failure_copy",
  copied: "agent_failure_copied",
  failed: "agent_failure_copy_failed",
} as const;

interface AgentFailureCardProps {
  failure: FailureObservation;
  engineKind?: string | null;
  announce?: boolean;
  onRetry?: () => void;
}

export function AgentFailureCard({ failure, engineKind, announce = false, onRetry }: Readonly<AgentFailureCardProps>) {
  const { t } = useTranslation("dashboard");
  const [open, setOpen] = useState(false);
  const [copyStatus, setCopyStatus] = useState<keyof typeof COPY_LABEL>("idle");
  const titleId = useId();
  const startup = failure.phase === "startup";
  const key = failureConclusionKey(failure);
  const sessionKind = useAssistantStore(s => s.sessionConfig?.engine_kind);
  const relevantKind = startup || key === "process_failed" || key === "turn_failed" ? engineKind ?? sessionKind : undefined;
  const availableUpdate = useHarnessUpdateForEngine(relevantKind);
  useEffect(() => {
    const { initialized, checkUpdates } = useHarnessStatusStore.getState();
    if (relevantKind && !initialized) void checkUpdates({ force: false });
  }, [relevantKind]);
  const reason = t(`agent_failure_conclusion_${key}`);
  const status = failure.summary.status;
  const raw = JSON.stringify(failure, null, 2);

  useEffect(() => {
    if (copyStatus === "idle") return;
    const timer = window.setTimeout(() => setCopyStatus("idle"), COPY_RESET_MS);
    return () => window.clearTimeout(timer);
  }, [copyStatus]);

  const copy = () => {
    void copyText(raw).then(() => setCopyStatus("copied"), () => setCopyStatus("failed"));
  };

  const Icon = startup ? Unplug : TriangleAlert;

  return (
    <section
      role={announce ? "alert" : undefined}
      aria-labelledby={titleId}
      className="flex w-full max-w-[40em] min-w-0 flex-col gap-1.5 rounded-lg border border-destructive/30 bg-destructive/5 px-3 py-2.5"
    >
      <div className="flex items-center gap-2">
        <Icon aria-hidden className="size-4 shrink-0 text-destructive" />
        <h3 id={titleId} title={reason} className="min-w-0 flex-1 truncate text-sm font-medium text-foreground">
          {reason}
        </h3>
        {typeof status === "number" && (
          <span className="font-mono text-xs text-subtle-foreground">{status}</span>
        )}
      </div>

      <Collapsible open={open} onOpenChange={setOpen} render={<div className="min-w-0" />}>
        <div className="flex flex-wrap items-center gap-1">
          {startup && onRetry && (
            <Button variant="outline" size="xs" onClick={onRetry}>
              <RotateCcw data-icon="inline-start" aria-hidden />
              {t("agent_failure_retry_startup")}
            </Button>
          )}
          <Link
            href={`~${settingsSectionPath("arcreel-agent")}`}
            className={buttonVariants({ variant: "ghost", size: "xs" })}
          >
            <Settings data-icon="inline-start" aria-hidden />
            {t("agent_failure_open_settings")}
          </Link>
          {availableUpdate && (
            <Link
              href={`~${settingsSectionPath("agent-harness")}`}
              className={buttonVariants({ variant: "ghost", size: "xs" })}
            >
              <ArrowUpCircle data-icon="inline-start" aria-hidden />
              {availableUpdate.latest_version
                ? t("agent_failure_update_harness", { name: availableUpdate.display_name, version: availableUpdate.latest_version })
                : t("agent_failure_update_harness_no_version", { name: availableUpdate.display_name })}
            </Link>
          )}
          <CollapsibleTrigger render={<Button variant="ghost" size="xs" className="ml-auto" />}>
            {t("agent_failure_details_label")}
            <ChevronRight
              data-icon="inline-end"
              aria-hidden
              className="transition-transform group-aria-expanded/button:rotate-90"
            />
          </CollapsibleTrigger>
        </div>
        <CollapsibleContent className="sg-agent-fold" inert={!open}>
          <div className="min-h-0 overflow-hidden">
            <div className="mt-2 flex flex-col gap-2 border-t border-destructive/20 pt-2 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-1">
                <span className="text-subtle-foreground">{t("agent_failure_payload_label")}</span>
                <Button variant="ghost" size="xs" onClick={copy}>
                  {copyStatus === "copied" ? <Check data-icon="inline-start" aria-hidden /> : <Copy data-icon="inline-start" aria-hidden />}
                  <span aria-live="polite">{t(COPY_LABEL[copyStatus])}</span>
                </Button>
              </div>
              <pre
                data-testid="failure-observation-json"
                // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- 诊断信息可用键盘滚动
                tabIndex={0}
                className="max-h-56 overflow-auto rounded-md bg-background/80 p-2 font-mono break-all whitespace-pre-wrap text-foreground"
              >
                {raw}
              </pre>
            </div>
          </div>
        </CollapsibleContent>
      </Collapsible>
    </section>
  );
}
