import { ChevronRight } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { Marker, MarkerContent } from "@/components/ui/marker";
import { TextBlock } from "./TextBlock";


export function CompactionMarker({ summary }: Readonly<{ summary?: string }>) {
  const { t } = useTranslation("dashboard");
  const text = summary?.trim();
  if (!text) {
    return (
      <Marker variant="separator">
        <MarkerContent>
          <span className="px-2 py-0.5 text-xs text-muted-foreground">{t("chat_compacted_label")}</span>
        </MarkerContent>
      </Marker>
    );
  }

  return (
    <Collapsible render={<div className="flex min-w-0 flex-col gap-2" />}>
      <Marker variant="separator">
        <MarkerContent>
          <CollapsibleTrigger render={<Button variant="ghost" size="xs" />}>
            {t("chat_compacted_label")}
            <ChevronRight
              data-icon="inline-end"
              aria-hidden
              className="transition-transform group-aria-expanded/button:rotate-90"
            />
          </CollapsibleTrigger>
        </MarkerContent>
      </Marker>
      <CollapsibleContent>
        <div className="max-w-[40em] rounded-lg bg-muted px-3 py-2 text-subtle-foreground">
          <TextBlock text={text} />
        </div>
      </CollapsibleContent>
    </Collapsible>
  );
}
