import { ChevronRight } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";

import { ApiRequestError } from "@/api/errors";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { errMsg } from "@/utils/async";

function diagnosticText(error: unknown): string | null {
  if (!(error instanceof ApiRequestError)) return null;
  const raw = error.diagnostic;
  if (typeof raw !== "object" || raw === null) return null;
  const { code, message } = raw as { code?: unknown; message?: unknown };
  const parts = [code, message].filter((part): part is string => typeof part === "string" && part.length > 0);
  return parts.length > 0 ? parts.join(": ") : null;
}

export function StudioErrorBanner({
  error,
  summary,
  action,
  className = "rounded-xl bg-(--sg-err-soft) p-3 text-destructive",
}: {
  error: unknown;
  summary?: string;
  action?: { label: string; onClick: () => void };
  className?: string;
}) {
  const { t } = useTranslation("common");
  const message = errMsg(error);
  const detail = diagnosticText(error) ?? (summary && summary !== message ? message : null);
  return (
    <div role="alert" className={cn("flex flex-col gap-1 text-sm", className)}>
      <div className="flex items-center gap-3">
        <span className="min-w-0 flex-1 wrap-break-word">{summary ?? message}</span>
        {action && (
          <Button variant="outline" size="sm" onClick={action.onClick}>
            {action.label}
          </Button>
        )}
      </div>
      {detail && (
        <Collapsible>
          <CollapsibleTrigger render={<Button variant="ghost" size="xs" className="-ml-2" />}>
            <ChevronRight aria-hidden className="transition-transform group-aria-expanded/button:rotate-90" />
            {t("error_details")}
          </CollapsibleTrigger>
          <CollapsibleContent>
            <p className="font-mono text-xs wrap-break-word text-muted-foreground" translate="no">
              {detail}
            </p>
          </CollapsibleContent>
        </Collapsible>
      )}
    </div>
  );
}
