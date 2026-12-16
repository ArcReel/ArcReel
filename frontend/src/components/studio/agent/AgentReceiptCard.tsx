import { ReceiptText } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { BatchReceipt } from "./model/receipts";

export function AgentReceiptCard({ receipt }: { receipt: BatchReceipt }) {
  const { t, i18n } = useTranslation("dashboard");
  const { done, total, failed, skipped, targets } = receipt;
  const complete = done > 0 && done === total && done === targets.length && !failed;
  const summary = [
    complete ? t("agent_batch_completed", { targets: targets.join(i18n.language.startsWith("zh") ? "、" : ", ") })
      : total > 0 && t("agent_batch_progress", { done, total }),
    failed > 0 && t("agent_batch_failed", { count: failed }),
    skipped > 0 && t("agent_batch_skipped", { count: skipped }),
  ].filter(Boolean).join(" · ");
  return (
    <section className="surface-well flex items-start gap-2 rounded-xl p-3 text-xs" aria-label={t("agent_receipt")}>
      <ReceiptText aria-hidden className="size-4 shrink-0 text-muted-foreground" />
      <div className="max-h-20 min-w-0 overflow-y-auto wrap-anywhere tabular-nums">
        <p>{summary || t("agent_receipt")}</p>
        {!complete && targets.length > 0 && <p className="mt-1 text-muted-foreground">{targets.join(" · ")}</p>}
      </div>
    </section>
  );
}
