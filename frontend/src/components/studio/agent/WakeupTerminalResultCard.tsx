import { BellRing } from "lucide-react";
import { useTranslation } from "react-i18next";

import type { ContentBlock } from "@/types";
import { WorkDetail, WorkRow } from "./WorkRow";

export function WakeupTerminalResultCard({ block }: Readonly<{ block: ContentBlock }>) {
  const { t } = useTranslation("dashboard");
  const payload = block.terminal_payload ?? {};
  const operation = block.operation || (typeof payload.operation === "string" ? payload.operation : "");
  const summary = typeof payload.summary === "string" ? payload.summary.trim() : "";
  const reason = block.reason || "dispatch_unconfirmed_after_crash";

  const reasonKey = `wakeup_reason_${reason}`;
  const reasonText = t(reasonKey, { defaultValue: t("wakeup_reason_generic") });

  return (
    <div role="status" data-testid="wakeup-terminal-result-card">
      <WorkRow
        icon={BellRing}
        name={t("wakeup_terminal_result_title")}
        summary={operation}
        status="warning"
        detail={
          <>
            <span className="block wrap-anywhere">{reasonText}</span>
            {summary && reason !== "delegated_task_interrupted_on_restart" && (
              <span className="block whitespace-pre-wrap wrap-anywhere">{summary}</span>
            )}
          </>
        }
      >
        {Object.keys(payload).length > 0 && (
          <WorkDetail label={t("wakeup_terminal_payload_details")} text={JSON.stringify(payload, null, 2)} />
        )}
      </WorkRow>
    </div>
  );
}
