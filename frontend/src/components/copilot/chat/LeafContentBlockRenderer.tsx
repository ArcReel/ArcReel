import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";
import type { ContentBlock } from "@/types";
import { Marker, MarkerContent } from "@/components/ui/marker";
import { ChatImage } from "./ChatImage";
import { TextBlock } from "./TextBlock";
import { ToolCallWithResult } from "./ToolCallWithResult";
import { stringifyResult } from "./utils";
import { WorkDetail, WorkRow } from "./WorkRow";
import { TOOL_RESULT_ICON } from "./work-label";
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
}

export function LeafContentBlockRenderer({
  block,
  index,
  streaming,
  announce,
  renderSubagent,
}: LeafContentBlockRendererProps) {
  if (!block || typeof block !== "object") {
    return null;
  }

  const blockType = block.type || "text";
  if (!block.type && import.meta.env.DEV) {
    console.warn("[ContentBlockRenderer] block missing type, falling back to text:", block);
  }

  switch (blockType) {
    case "text":
      return <TextBlock key={block.id ?? `block-${index}`} text={block.text} />;

    case "tool_use":
      if ((block.name === "Agent" || block.name === "Task" || block.sub_turns) && renderSubagent) {
        return renderSubagent(block, index);
      }
      if (block.name === "Skill") {
        return (
          <SkillChip
            key={block.id ?? `block-${index}`}
            name={extractSkillName(block.input)}
            args={extractSkillArgs(block.input)}
            pending={block.result === undefined}
            failed={block.is_error}
            result={block.result}
          />
        );
      }
      return (
        <ToolCallWithResult
          key={block.id ?? `block-${index}`}
          block={block}
        />
      );

    case "tool_result":
      return <StandaloneToolResult key={block.id ?? `block-${index}`} block={block} />;

    case "skill_invocation":
      return (
        <SkillChip
          key={block.id ?? `block-${index}`}
          name={block.skill_name}
          args={block.skill_args}
        />
      );

    case "thinking":
      return (
        <ThinkingBlock
          key={block.id ?? `block-${index}`}
          thinking={block.thinking}
          streaming={streaming}
        />
      );

    case "task_progress":
      return (
        <TaskProgressBlock
          key={block.id ?? `block-${index}`}
          block={block}
        />
      );

    case "interrupt_notice":
      return <InterruptNoticeBlock key={block.id ?? `block-${index}`} />;

    case "question_answer":
      return <QuestionAnswerBlock key={block.id ?? `block-${index}`} block={block} />;

    case "agent_failure":
      return block.failure ? <AgentFailureCard failure={block.failure} announce={announce} /> : null;

    case "compact_summary":
      return <CompactionMarker key={block.id ?? `block-${index}`} summary={block.text} />;

    case "wakeup_terminal_result":
      return <WakeupTerminalResultCard key={block.id ?? block.delivery_id ?? `block-${index}`} block={block} />;

    case "image":
      if (block.source?.data && block.source?.media_type) {
        return (
          <ChatImage
            key={block.id ?? `block-${index}`}
            src={`data:${block.source.media_type};base64,${block.source.data}`}
            index={index + 1}
            variant="inline"
          />
        );
      }
      return null;

    default: {
      const fallback = block.text
        || (typeof block.content === "string" ? block.content : null)
        || JSON.stringify(block);
      return <TextBlock key={block.id ?? `block-${index}`} text={fallback} />;
    }
  }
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
          <dd className="font-medium">{label}</dd>
        </div>
      ))}
    </dl>
  );
}
