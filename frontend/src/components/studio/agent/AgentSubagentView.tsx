import { ArrowLeft } from "lucide-react";
import { Button } from "@/components/ui/button";
import { createContext, useContext, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import type { ContentBlock } from "@/types";
import { useArrivedFailures } from "./arrived-failures";
import { LeafContentBlockRenderer } from "./LeafContentBlockRenderer";
import { TextBlock } from "./TextBlock";
import { CodeBlockFocusDelegatedContext, useKeepCodeBlockFocus } from "./model/StreamMarkdown";
import { WorkRow, useSessionDone } from "./WorkRow";
import { SUBAGENT_ICON, segmentWorkBlocks, type WorkStatus } from "./model/work-label";


/** 子 Agent 在消息里只留一行入口，点开进入只读子会话。 */
export const SubagentNavContext = createContext<((blockId: string) => void) | null>(null);

function deriveStatus(block: ContentBlock, sessionDone: boolean): WorkStatus {
  const task = block.task_info;
  if (task?.task_status === "failed" || block.is_error) return "error";
  if (task?.task_status === "completed" || block.result !== undefined) return "ok";
  if (task?.task_status === "stopped") return "stopped";
  return sessionDone ? "stopped" : "running";
}

export function deriveDescription(block: ContentBlock): string {
  const input = block.input ?? {};
  const fromInput = typeof input.description === "string" ? input.description : "";
  const fromTask = block.task_info?.description ?? "";
  const fromPrompt = typeof input.prompt === "string" ? input.prompt : "";
  return fromInput || fromTask || fromPrompt;
}

export function renderSubagent(block: ContentBlock, index: number) {
  return <SubagentLink key={block.id ?? `block-${index}`} block={block} />;
}

function SubagentLink({ block }: { block: ContentBlock }) {
  const { t } = useTranslation("dashboard");
  const sessionDone = useSessionDone();
  const status = deriveStatus(block, sessionDone);
  const openSubagent = useContext(SubagentNavContext);

  const arrived = useArrivedFailures();
  const subTurns = block.sub_turns ?? [];
  const subBlocks = subTurns.flatMap((turn) => (Array.isArray(turn.content) ? turn.content : []));
  const announced = new Set(
    subTurns.flatMap((turn) =>
      turn.uuid !== undefined && arrived.has(turn.uuid) && Array.isArray(turn.content) ? turn.content : [],
    ),
  );
  const conclusion = subagentConclusion(block);
  const tokens = status === "running" ? block.task_info?.usage?.total_tokens : undefined;
  const summary = [deriveDescription(block), tokens != null ? t("subagent_tokens", { count: tokens }) : ""]
    .filter(Boolean)
    .join(" · ");

  if (openSubagent && block.id) {
    const id = block.id;
    return (
      <WorkRow
        icon={SUBAGENT_ICON}
        name={t("subagent_card_label")}
        summary={summary}
        status={status}
        onOpen={() => openSubagent(id)}
      />
    );
  }

  return (
    <WorkRow icon={SUBAGENT_ICON} name={t("subagent_card_label")} summary={summary} status={status}>
      {(subBlocks.length > 0 || conclusion) && (
        <SubagentBody subBlocks={subBlocks} announced={announced} conclusion={conclusion} />
      )}
    </WorkRow>
  );
}

/** 子 Agent 的过程与结论；在只读子会话里整页显示。 */
function SubagentBody({
  subBlocks,
  announced,
  conclusion,
}: {
  subBlocks: ContentBlock[];
  announced: ReadonlySet<ContentBlock>;
  conclusion: string;
}) {
  const { t } = useTranslation("dashboard");
  return (
    <>
      {subBlocks.length > 0 && (
        <SubagentNavContext.Provider value={null}>
          <SubTimeline blocks={subBlocks} announced={announced} />
        </SubagentNavContext.Provider>
      )}
      {conclusion && (
        <div className="flex min-w-0 flex-col gap-0.5">
          <p className="text-xs text-muted-foreground">{t("work_subagent_conclusion")}</p>
          <div className="text-xs text-subtle-foreground">
            <TextBlock text={conclusion} size="compact" />
          </div>
        </div>
      )}
    </>
  );
}

function subagentConclusion(block: ContentBlock): string {
  return (typeof block.result === "string" ? block.result : (block.task_info?.summary ?? "")).trim();
}

function SubTimeline({
  blocks,
  announced,
}: {
  blocks: ContentBlock[];
  announced: ReadonlySet<ContentBlock>;
}) {
  return (
    <div className="flex min-w-0 flex-col gap-1.5 text-xs text-subtle-foreground">
      {segmentWorkBlocks(blocks).map(({ work, items }) =>
        work ? (
          <div key={items[0].index} className="flex min-w-0 flex-col">
            {items.map(({ block, index }) => (
              <div key={block.id ?? index} className="contents">
                <LeafContentBlockRenderer block={block} index={index} announce={announced.has(block)} renderSubagent={renderSubagent} />
              </div>
            ))}
          </div>
        ) : items[0].block.type === "text" ? (
          <TextBlock key={items[0].block.id ?? items[0].index} text={items[0].block.text} size="compact" />
        ) : (
          <div key={items[0].block.id ?? items[0].index} className="contents">
            <LeafContentBlockRenderer
              block={items[0].block}
              index={items[0].index}
              announce={announced.has(items[0].block)}
              renderSubagent={renderSubagent}
            />
          </div>
        ),
      )}
    </div>
  );
}

export function AgentSubagentView({ block, onBack }: { block: ContentBlock; onBack: () => void }) {
  const back = useRef<HTMLButtonElement>(null);
  const [container, setContainer] = useState<HTMLDivElement | null>(null);
  useKeepCodeBlockFocus(container);
  useEffect(() => { back.current?.focus({ preventScroll: true }); }, [block.id]);
  const { t } = useTranslation("dashboard");
  const subBlocks = (block.sub_turns ?? []).flatMap((turn) => (Array.isArray(turn.content) ? turn.content : []));
  const conclusion = subagentConclusion(block);
  return (
    <>
      <div
        ref={setContainer}
        data-testid="studio-agent-subagent"
        className="relative flex min-h-0 flex-1 flex-col gap-2 overflow-y-auto px-3 pb-3"
      >
        <CodeBlockFocusDelegatedContext.Provider value={true}>
          {subBlocks.length > 0 || conclusion ? (
            <SubagentBody subBlocks={subBlocks} announced={new Set()} conclusion={conclusion} />
          ) : (
            <p className="text-xs text-muted-foreground">{t("studio_agent_subagent_empty")}</p>
          )}
        </CodeBlockFocusDelegatedContext.Provider>
      </div>
      <div className="shrink-0 border-t p-3">
        <Button ref={back} variant="outline" className="w-full" onClick={onBack}>
          <ArrowLeft aria-hidden />{t("studio_agent_subagent_back")}
        </Button>
      </div>
    </>
  );
}
