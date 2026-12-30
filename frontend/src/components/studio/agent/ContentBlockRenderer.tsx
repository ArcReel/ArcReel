import type { ContentBlock } from "@/types";
import { LeafContentBlockRenderer } from "./LeafContentBlockRenderer";
import { renderDelegatedReport, renderSubagent } from "./AgentSubagentView";

interface ContentBlockRendererProps {
  block: ContentBlock;
  index: number;
  streaming?: boolean;
  announce?: boolean;
}

export function ContentBlockRenderer({ block, index, streaming, announce }: ContentBlockRendererProps) {
  return (
    <LeafContentBlockRenderer
      block={block}
      index={index}
      streaming={streaming}
      announce={announce}
      renderSubagent={renderSubagent}
      renderDelegatedReport={renderDelegatedReport}
    />
  );
}
