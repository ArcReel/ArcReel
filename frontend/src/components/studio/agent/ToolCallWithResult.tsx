import { useTranslation } from "react-i18next";
import type { ContentBlock } from "@/types";
import { WorkDetail, WorkRow, useSessionDone, useToolLabel } from "./WorkRow";
import { toolReceipt } from "./model/receipts";
import { stringifyResult } from "./model/utils";
import { toolStatus } from "./model/work-label";

export function useToolCallLabel(block: ContentBlock) {
  const { t } = useTranslation("dashboard");
  const label = useToolLabel(block.name ?? "", block.input);
  const receipt = toolReceipt(block);
  if (receipt?.kind !== "batch") return { ...label, targets: "" };
  const { done, total, failed, skipped, targets } = receipt;
  const complete = done > 0 && done === total && done === targets.length && !failed;
  const summary = [
    complete ? t("agent_batch_completed", { targets: targets.join(t("tool_summary_separator")) })
      : total > 0 && t("agent_batch_progress", { done, total }),
    failed > 0 && t("agent_batch_failed", { count: failed }),
    skipped > 0 && t("agent_batch_skipped", { count: skipped }),
  ].filter(Boolean).join(" · ");
  return { ...label, summary: summary || label.summary, targets: targets.join("\n") };
}

export function ToolCallWithResult({ block }: { block: ContentBlock }) {
  const { t } = useTranslation("dashboard");
  const sessionDone = useSessionDone();
  const { name, summary, icon, targets } = useToolCallLabel(block);
  const status = toolStatus(block, sessionDone);
  const input = block.input && Object.keys(block.input).length > 0 ? JSON.stringify(block.input, null, 2) : "";
  const result = stringifyResult(block.result);

  return (
    <WorkRow icon={icon} name={name || t("work_tool_fallback")} summary={summary} status={status}>
      {(input || result) && (
        <>
          {targets && <WorkDetail label={t("agent_receipt")} text={targets} />}
          {input && <WorkDetail label={t("tool_call_input_label")} text={input} />}
          {result && <WorkDetail label={t("tool_call_result_label")} text={result} error={status === "error"} />}
        </>
      )}
    </WorkRow>
  );
}
