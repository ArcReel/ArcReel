import { BellRing } from "lucide-react";
import { useTranslation } from "react-i18next";

import type { ContentBlock } from "@/types";

export function WakeupTerminalResultCard({ block }: Readonly<{ block: ContentBlock }>) {
  const { t } = useTranslation("dashboard");
  const payload = block.terminal_payload ?? {};
  const operation = block.operation || (typeof payload.operation === "string" ? payload.operation : "");
  const summary = typeof payload.summary === "string" ? payload.summary.trim() : "";
  const reason = block.reason || "dispatch_unconfirmed_after_crash";

  const reasonKey = `wakeup_reason_${reason}`;
  const reasonText = t(reasonKey, { defaultValue: t("wakeup_reason_generic") });

  return (
    <div
      role="status"
      data-testid="wakeup-terminal-result-card"
      className="flex flex-col gap-2 rounded-lg border border-warn/40 bg-warn/10 p-3 text-xs"
    >
      <div className="flex items-center gap-2 font-medium text-foreground">
        <BellRing className="size-3.5 shrink-0 text-warn" aria-hidden />
        <span>{t("wakeup_terminal_result_title")}</span>
        {operation && (
          <code className="rounded bg-muted px-1.5 py-0.5 font-mono text-xs text-muted-foreground">
            {operation}
          </code>
        )}
      </div>
      <p className="text-muted-foreground">{reasonText}</p>
      {summary && reason !== "delegated_task_interrupted_on_restart" && (
        <p className="whitespace-pre-wrap wrap-anywhere text-foreground">{summary}</p>
      )}
      {Object.keys(payload).length > 0 && (
        <details className="text-muted-foreground">
          <summary className="cursor-pointer select-none">{t("wakeup_terminal_payload_details")}</summary>
          <pre className="relative mt-1 max-h-40 overflow-y-auto rounded border border-border bg-card p-2 font-mono text-xs whitespace-pre-wrap wrap-anywhere text-foreground">
            {JSON.stringify(payload, null, 2)}
          </pre>
        </details>
      )}
    </div>
  );
}
