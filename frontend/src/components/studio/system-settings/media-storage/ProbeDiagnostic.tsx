import { ChevronRight } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import type { ObjectStorageProbeDiagnostic } from "@/types";

export function ProbeDiagnostic({ diagnostic, className }: {
  diagnostic: ObjectStorageProbeDiagnostic | null | undefined;
  className?: string;
}) {
  const { t } = useTranslation("common");
  if (!diagnostic) return null;
  const parts: string[] = [];
  if (diagnostic.code) parts.push(diagnostic.code);
  if (typeof diagnostic.status === "number") parts.push(`HTTP ${diagnostic.status}`);
  if (diagnostic.message) parts.push(diagnostic.message);
  if (!parts.length) return null;

  return (
    <Collapsible className={className}>
      <CollapsibleTrigger render={<Button variant="ghost" size="xs" className="-ml-2" />}>
        <ChevronRight aria-hidden className="transition-transform group-aria-expanded/button:rotate-90" />
        {t("error_details")}
      </CollapsibleTrigger>
      <CollapsibleContent>
        <p className="font-mono text-xs wrap-break-word text-muted-foreground" translate="no">
          {parts.join(": ")}
        </p>
      </CollapsibleContent>
    </Collapsible>
  );
}
