import { ReceiptText } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { BatchReceipt } from "./model/receipts";

export function AgentReceiptCard({ receipt }: { receipt: BatchReceipt }) {
  const { t } = useTranslation("dashboard");
  return <section className="surface-well space-y-1 rounded-xl p-3 text-xs">
    <h4 className="flex items-center gap-2 font-semibold"><ReceiptText aria-hidden className="size-4" />
      {t("agent_receipt")}<span className="min-w-0 truncate font-normal text-muted-foreground">{receipt.id}</span>
    </h4>
    <p className="tabular-nums">{t("agent_batch_counts", { ...receipt })}</p>
    <p className="max-h-20 overflow-y-auto wrap-anywhere text-muted-foreground">{receipt.targets.join(" · ")}</p>
  </section>;
}
