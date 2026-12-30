import { isSubagentBlock } from "@/utils/agent/subagent";
import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";
import type { ContentBlock } from "@/types";
import { isPlanBlock } from "./model/display-items";
import { AgentPlanCard } from "./AgentPlanCard";
import { Marker, MarkerContent } from "@/components/ui/marker";
import { ChatImage } from "./ChatImage";
import { TextBlock } from "./TextBlock";
import { ToolCallWithResult } from "./ToolCallWithResult";
import { stringifyResult } from "./model/utils";
import { WorkDetail, WorkRow } from "./WorkRow";
import { TOOL_RESULT_ICON } from "./model/work-label";
import { ThinkingBlock } from "./ThinkingBlock";
import { SkillChip } from "./SkillChip";
import { TaskProgressBlock } from "./TaskProgressBlock";
import { AgentFailureCard } from "./AgentFailureCard";
import { CompactionMarker } from "./CompactionMarker";
import { WakeupTerminalResultCard } from "./WakeupTerminalResultCard";

export interface LeafContentBlockRendererProps {
  block: ContentBlock;
  index: number;
  streaming?: boolean;
  announce?: boolean;
  renderSubagent?: (block: ContentBlock, index: number) => ReactNode;
  renderDelegatedReport?: (block: ContentBlock, index: number) => ReactNode;
}

type BlockRenderer = (props: LeafContentBlockRendererProps, key: string) => ReactNode;

function renderToolUseBlock(
  { block, index, renderSubagent }: LeafContentBlockRendererProps,
  key: string,
): ReactNode {
  if (isSubagentBlock(block) && renderSubagent) {
    return renderSubagent(block, index);
  }
  if (isPlanBlock(block)) {
    return <AgentPlanCard key={key} todos={block.input.todos} />;
  }
  if (block.name === "Skill") {
    return (
      <SkillChip
        key={key}
        name={extractSkillName(block.input)}
        args={extractSkillArgs(block.input)}
        pending={block.result === undefined}
        failed={block.is_error}
        result={block.result}
      />
    );
  }
  return <ToolCallWithResult key={key} block={block} />;
}

function renderInlineImageBlock(
  { block, index }: LeafContentBlockRendererProps,
  key: string,
): ReactNode {
  if (!block.source?.data || !block.source?.media_type) {
    return null;
  }
  return (
    <ChatImage
      key={key}
      src={`data:${block.source.media_type};base64,${block.source.data}`}
      index={index + 1}
      variant="inline"
    />
  );
}

function renderFallbackBlock(
  { block }: LeafContentBlockRendererProps,
  key: string,
): ReactNode {
  const fallback = block.text
    || (typeof block.content === "string" ? block.content : null)
    || JSON.stringify(block);
  return <TextBlock key={key} text={fallback} />;
}

const BLOCK_RENDERERS: Record<string, BlockRenderer> = {
  text: ({ block }, key) => <TextBlock key={key} text={block.text} />,
  tool_use: renderToolUseBlock,
  tool_result: ({ block }, key) => <StandaloneToolResult key={key} block={block} />,
  skill_invocation: ({ block }, key) => (
    <SkillChip key={key} name={block.skill_name} args={block.skill_args} />
  ),
  thinking: ({ block, streaming }, key) => (
    <ThinkingBlock key={key} thinking={block.thinking} streaming={streaming} />
  ),
  task_progress: ({ block }, key) => <TaskProgressBlock key={key} block={block} />,
  interrupt_notice: (_props, key) => <InterruptNoticeBlock key={key} />,
  question_answer: ({ block }, key) => <QuestionAnswerBlock key={key} block={block} />,
  agent_failure: ({ block, announce }) => (
    block.failure ? <AgentFailureCard failure={block.failure} announce={announce} /> : null
  ),
  compact_summary: ({ block }, key) => <CompactionMarker key={key} summary={block.text} />,
  wakeup_terminal_result: ({ block, index }) => (
    <WakeupTerminalResultCard key={block.id ?? block.delivery_id ?? `block-${index}`} block={block} />
  ),
  delegated_task_report: ({ block, index, renderDelegatedReport }) => (
    renderDelegatedReport ? renderDelegatedReport(block, index) : null
  ),
  image: renderInlineImageBlock,
};

export function LeafContentBlockRenderer(props: LeafContentBlockRendererProps) {
  const { block, index } = props;
  if (!block || typeof block !== "object") {
    return null;
  }

  const blockType = block.type || "text";
  if (!block.type && import.meta.env.DEV) {
    console.warn("[ContentBlockRenderer] block missing type, falling back to text:", block);
  }

  const key = block.id ?? `block-${index}`;
  const renderer = Object.hasOwn(BLOCK_RENDERERS, blockType)
    ? BLOCK_RENDERERS[blockType]
    : renderFallbackBlock;
  return renderer(props, key);
}

function extractSkillName(input: Record<string, unknown> | undefined): string {
  if (!input) return "";
  return (typeof input.skill === "string" && input.skill)
    || (typeof input.name === "string" && input.name)
    || "";
}

function extractSkillArgs(input: Record<string, unknown> | undefined): string {
  if (!input) return "";
  return typeof input.args === "string" ? input.args : "";
}

function StandaloneToolResult({ block }: Readonly<{ block: ContentBlock }>) {
  const { t } = useTranslation("dashboard");
  const result = stringifyResult(block.content);
  const firstLine = result.split("\n").find((line) => line.trim())?.trim() ?? "";
  return (
    <WorkRow
      icon={TOOL_RESULT_ICON}
      name={t("work_tool_result")}
      summary={firstLine}
      status={block.is_error ? "error" : "ok"}
    >
      {result && <WorkDetail label={t("tool_call_result_label")} text={result} error={block.is_error} />}
    </WorkRow>
  );
}

function InterruptNoticeBlock() {
  const { t } = useTranslation("dashboard");
  return (
    <Marker variant="separator">
      <MarkerContent>{t("chat_interrupt_notice")}</MarkerContent>
    </Marker>
  );
}

function QuestionAnswerBlock({ block }: Readonly<{ block: ContentBlock }>) {
  const answers =
    block.answers && Object.keys(block.answers).length > 0 ? block.answers : null;
  if (!answers) return <p className="whitespace-pre-wrap">{block.text}</p>;
  return (
    <dl className="flex flex-col gap-1.5">
      {Object.entries(answers).map(([question, label]) => (
        <div key={question} className="min-w-0">
          <dt className="text-muted-foreground">{question}</dt>
          <dd className="whitespace-pre-wrap">{label}</dd>
        </div>
      ))}
    </dl>
  );
}
