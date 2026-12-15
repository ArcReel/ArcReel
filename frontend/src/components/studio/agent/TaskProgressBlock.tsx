import { useTranslation } from "react-i18next";
import type { ContentBlock } from "@/types";
import { WorkDetail, WorkRow, useSessionDone } from "./WorkRow";
import { BACKGROUND_TASK_ICON, type WorkStatus } from "./model/work-label";


function taskStatus(block: ContentBlock, sessionDone: boolean): WorkStatus | null {
  switch (block.status) {
    case "task_started":
    case "task_progress":
      return sessionDone ? "stopped" : "running";
    case "task_notification":
      if (block.task_status === "failed" || block.task_status === "timeout") return "error";
      return block.task_status === "completed" ? "ok" : "stopped";
    default:
      return null;
  }
}

export function TaskProgressBlock({ block }: { block: ContentBlock }) {
  const { t } = useTranslation("dashboard");
  const sessionDone = useSessionDone();
  const status = taskStatus(block, sessionDone);
  if (!status) return null;

  const timeoutSummary =
    block.task_status === "timeout" && typeof block.timeout_seconds === "number"
      ? t("delegated_task_timeout_summary", { seconds: block.timeout_seconds })
      : null;
  const effectiveSummary = block.summary?.trim() || timeoutSummary || "";
  const text = (status === "running" || status === "stopped" ? block.description : effectiveSummary || block.description) ?? "";
  const tokens = status === "running" ? block.usage?.total_tokens : undefined;
  const summary = [text, tokens != null ? t("subagent_tokens", { count: tokens }) : ""].filter(Boolean).join(" · ");
  const input = block.description?.trim() ? block.description : "";
  const output = effectiveSummary;

  return (
    <WorkRow icon={BACKGROUND_TASK_ICON} name={t("work_background_task")} summary={summary} status={status}>
      {(input || output) && (
        <>
          {input && <WorkDetail label={t("tool_call_input_label")} text={input} />}
          {output && <WorkDetail label={t("tool_call_result_label")} text={output} error={status === "error"} />}
        </>
      )}
    </WorkRow>
  );
}
