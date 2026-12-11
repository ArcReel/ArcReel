import type { ContentBlock } from "@/types";
import { LeafContentBlockRenderer } from "./LeafContentBlockRenderer";
import { SubagentCard } from "./SubagentCard";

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
      renderSubagent={(subagentBlock, subagentIndex) => (
        <SubagentCard
          key={subagentBlock.id ?? `block-${subagentIndex}`}
          block={subagentBlock}
          renderBlock={(props) => <ContentBlockRenderer {...props} />}
        />
      )}
    />
  );
}
