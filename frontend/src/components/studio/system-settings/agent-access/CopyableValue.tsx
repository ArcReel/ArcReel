import { useId } from "react";
import { Check, Copy } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";

import { Button } from "@/components/ui/button";
import { useCopyFeedback } from "@/hooks/useCopyFeedback";
import { useAppStore } from "@/stores/app-store";

const COPIED_RESET_MS = 2000;

interface CopyableValueProps {
  label?: string;
  value: string;
  copyLabel: string;
  multiline?: boolean;
  className?: string;
}

export function CopyableValue({ label, value, copyLabel, multiline = false, className }: CopyableValueProps) {
  const { t } = useTranslation(["dashboard", "common"]);
  const labelId = useId();
  const { copied, copy } = useCopyFeedback({
    resetMs: COPIED_RESET_MS,
    onError: () => useAppStore.getState().pushToast(t("dashboard:access_copy_failed"), "error"),
  });
  const handleCopy = () => copy(value);

  return (
    <div role="group" aria-labelledby={label ? labelId : undefined} className={cn("flex flex-col gap-1.5", className)}>
      {label && (
        <span id={labelId} className="text-xs font-medium text-muted-foreground">
          {label}
        </span>
      )}
      <div className="flex items-start gap-2 rounded-lg border border-border bg-background py-1.5 pr-1.5 pl-3">
        <code
          translate="no"
          className={cn(
            "min-w-0 flex-1 self-center font-mono text-xs/5 text-foreground",
            multiline ? "whitespace-pre-wrap wrap-break-word" : "break-all",
          )}
        >
          {value}
        </code>
        <Button
          variant="ghost"
          size="sm"
          onClick={handleCopy}
          aria-label={copied ? undefined : copyLabel}
          className="shrink-0"
        >
          {copied ? <Check className="text-good" aria-hidden data-icon="inline-start" /> : <Copy aria-hidden data-icon="inline-start" />}
          {copied ? t("common:copied") : t("common:copy")}
        </Button>
      </div>
      <span role="status" className="sr-only">
        {copied ? t("common:copied") : ""}
      </span>
    </div>
  );
}
