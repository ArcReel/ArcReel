import { memo, useState } from "react";
import { ChevronRight, ListChecks } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { cn } from "cn";
import type { BlockSegment } from "./model/work-label";
import type { ContentBlock } from "@/types";
import { ContentBlockRenderer } from "./ContentBlockRenderer";
import { toolReceipt } from "./model/receipts";
import { AgentReceiptCard } from "./AgentReceiptCard";
import { AgentEditDiffCard } from "./AgentEditDiffCard";

// Committed tool blocks retain their identity as the assistant streams the rest of the reply.
const ToolReceipt = memo(function ToolReceipt({ block }: { block: ContentBlock }) {
  const receipt = toolReceipt(block);
  if (!receipt) return null;
  return receipt.kind === "edit" ? <AgentEditDiffCard receipt={receipt} /> : <AgentReceiptCard receipt={receipt} />;
});

export function AgentWorkGroup({ items, streaming }: { items: BlockSegment["items"]; streaming: boolean }) {
  const { t } = useTranslation("dashboard");
  const [expanded, setExpanded] = useState(false);
  const failed = items.some(({ block }) => block.is_error);
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <Button variant="ghost" size="xs" className={cn("self-start", failed ? "text-destructive" : "text-muted-foreground")}
        aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
        <ListChecks aria-hidden />{t("agent_steps", { n: items.length })}
        <ChevronRight aria-hidden className={cn("transition-transform", expanded && "rotate-90")} />
      </Button>
      {expanded && (
        <div className="border-l border-border pl-2">
          {items.map(({ block, index }, i) => (
            <ContentBlockRenderer key={block.id ?? index} block={block} index={index} streaming={streaming && i === items.length - 1} />
          ))}
        </div>
      )}
      {items.map(({ block, index }) => <ToolReceipt key={block.id ?? index} block={block} />)}
    </div>
  );
}
