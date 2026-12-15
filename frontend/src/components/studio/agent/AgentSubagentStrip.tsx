import { Bot } from "lucide-react";
import { cn } from "cn";
import { useTranslation } from "react-i18next";
import type { ContentBlock } from "@/types";
import { deriveDescription, deriveStatus } from "./AgentSubagentView";
import { useSessionDone } from "./WorkRow";

export function AgentSubagentStrip({ blocks, onOpen }: { blocks: ContentBlock[]; onOpen: (id: string) => void }) {
  const { t } = useTranslation("dashboard");
  const sessionDone = useSessionDone();
  return (
    <nav aria-label={t("studio_agent_subagents")} className="relative flex shrink-0 gap-1 overflow-x-auto px-3 pb-2" data-testid="studio-agent-subagents">
      {blocks.map((block) => {
        const status = deriveStatus(block, sessionDone);
        return (
          <button
            key={block.id}
            type="button"
            data-status={status}
            onClick={() => block.id && onOpen(block.id)}
            className="inline-flex h-7 max-w-48 shrink-0 items-center gap-1.5 rounded-md border border-border px-2 text-xs outline-none hover:bg-muted focus-visible:ring-3 focus-visible:ring-ring/50"
          >
            <Bot
              aria-hidden
              className={cn(
                "size-3.5 shrink-0",
                status === "running" ? "text-primary" : status === "error" ? "text-destructive" : "text-muted-foreground",
              )}
            />
            <span className="min-w-0 truncate">{deriveDescription(block) || t("subagent_card_label")}</span>
          </button>
        );
      })}
    </nav>
  );
}
