import { memo, useCallback, useEffect, useState, useImperativeHandle, useMemo, type Ref } from "react";
import { AgentEmptyState } from "./AgentEmptyState";
import { useTranslation } from "react-i18next";
import type { MessageAttachment, TimelineEntry } from "@/types";
import { AgentTranscriptSkeleton } from "../shared/StudioSkeleton";
import {
  MessageScroller,
  MessageScrollerButton,
  MessageScrollerContent,
  MessageScrollerItem,
  MessageScrollerProvider,
  MessageScrollerViewport,
  useMessageScroller,
} from "@/components/ui/message-scroller";
import { hasActiveQueuedMessages, useAssistantStore } from "@/stores/assistant-store";
import { AgentFailureCard } from "./AgentFailureCard";
import { ArrivedFailuresContext } from "./arrived-failures";
import { buildTimelineTail, splitCommittedRows, type CommittedTimeline, type TimelineRow } from "./model/timeline-rows";
import { CodeBlockFocusDelegatedContext, preloadStreamMarkdown, useKeepCodeBlockFocus } from "./model/StreamMarkdown";
import { AssistantTextRow, MessageRow } from "./MessageRow";
import { ContentBlockRenderer } from "./ContentBlockRenderer";
import { ThinkingTimelineRow, TimelineWorkRow, WorkingTimelineRow } from "./TimelineWorkRows";
import { canEditUserTurn } from "./model/utils";


export interface AgentMessageListHandle {
  scrollToEnd: () => void;
}

interface AgentMessageListProps {
  ref?: Ref<AgentMessageListHandle>;
  onSubmitEdit?: (turnUuid: string, text: string, files: MessageAttachment[]) => void;
  onRetryStartup?: () => void;
}

export function AgentMessageList(props: AgentMessageListProps) {
  return (
    <MessageScrollerProvider autoScroll defaultScrollPosition="end">
      <AgentMessageListBody {...props} />
    </MessageScrollerProvider>
  );
}

interface MessageListRowsProps {
  committed: CommittedTimeline;
  active: boolean;
  startedAtMs: number | null;
  settledDurations: Record<string, number>;
  expandedWorkGroups: ReadonlySet<string>;
  setGroupOpen: (key: string, open: boolean) => void;
  editingTurnUuid: string | null;
  sending: boolean;
  hasPendingQuestion: boolean;
  hasQueuedMessages: boolean;
  onStartEdit: (turnUuid: string) => void;
  onCancelEdit: () => void;
  onSubmitEdit?: (turnUuid: string, text: string, files: MessageAttachment[]) => void;
}

function renderContent(row: TimelineRow, props: MessageListRowsProps) {
  switch (row.kind) {
    case "user": {
      const { turn } = row;
      const editing = Boolean(turn.uuid) && turn.uuid === props.editingTurnUuid;
      return (
        <MessageRow
          turn={turn}
          editable={Boolean(props.onSubmitEdit) && canEditUserTurn(turn, {
            hasPendingQuestion: props.hasPendingQuestion, isSending: props.sending, hasQueuedMessages: props.hasQueuedMessages,
          })}
          editing={editing}
          submitting={editing && props.sending}
          onStartEdit={props.onStartEdit}
          onCancelEdit={props.onCancelEdit}
          onSubmitEdit={props.onSubmitEdit}
        />
      );
    }
    case "assistant-text": return <AssistantTextRow row={row} />;
    case "working": return <WorkingTimelineRow startedAtMs={row.startedAtMs} />;
    case "thinking": return <ThinkingTimelineRow />;
    case "turn-fold":
    case "work-single":
    case "work-live":
    case "work-group": {
      const groupKey = row.kind === "work-single" ? row.key : row.groupKey;
      return (
        <TimelineWorkRow
          row={row}
          observedMs={row.kind === "turn-fold" ? props.settledDurations[row.anchor] : undefined}
          open={props.expandedWorkGroups.has(groupKey)}
          onOpenChange={open => props.setGroupOpen(groupKey, open)}
        />
      );
    }
    case "system": return <ContentBlockRenderer block={row.block} index={row.index} announce={row.announce} />;
    case "subagent": return <ContentBlockRenderer block={row.block} index={row.index} />;
    case "inline-block": return <ContentBlockRenderer block={row.block} index={row.index} streaming={row.streaming} />;
  }
}

const spacing = { work: "pb-1", tight: "pb-2", turn: "pb-4" };

function renderRow(row: TimelineRow, props: MessageListRowsProps) {
  return (
    <MessageScrollerItem key={row.key} messageId={row.key} className={spacing[row.spacing]}>
      {renderContent(row, props)}
    </MessageScrollerItem>
  );
}

const MessageListRows = memo(MessageListRowsBody);

function MessageListRowsBody(props: MessageListRowsProps) {
  const draftTurn = useAssistantStore((s) => s.draftTurn);
  const frozenRows = useMemo(() => props.committed.frozen.map((item) => renderRow(item, props)), [props]);
  const tailItems = buildTimelineTail(props.committed, draftTurn, props);
  // Keep one keyed sibling list when a reply moves from the tail into history.
  return frozenRows.concat(tailItems.map((item) => renderRow(item, props)));
}

function useRunClock(active: boolean, anchor: string | null) {
  const [run, setRun] = useState<{ anchor: string | null; startedAtMs: number } | null>(
    () => active ? { anchor, startedAtMs: Date.now() } : null,
  );
  const [settledDurations, setSettledDurations] = useState<Record<string, number>>({});
  if (active) {
    if (!run) {
      setRun(() => ({ anchor, startedAtMs: Date.now() }));
    } else if (run.anchor !== anchor) {
      if (run.anchor !== null) {
        const previousAnchor = run.anchor;
        setSettledDurations(previous => ({ ...previous, [previousAnchor]: Date.now() - run.startedAtMs }));
      }
      setRun(previous => ({
        anchor,
        startedAtMs: previous?.anchor === null ? previous.startedAtMs : Date.now(),
      }));
    }
  } else if (run) {
    if (run.anchor !== null) {
      const previousAnchor = run.anchor;
      setSettledDurations(previous => ({ ...previous, [previousAnchor]: Date.now() - run.startedAtMs }));
    }
    setRun(null);
  }
  return { startedAtMs: run?.startedAtMs ?? null, settledDurations };
}

function AgentMessageListBody({ ref, onSubmitEdit, onRetryStartup }: AgentMessageListProps) {
  const { t } = useTranslation("dashboard");
  const { scrollToEnd } = useMessageScroller();
  useImperativeHandle(ref, () => ({ scrollToEnd: () => void scrollToEnd() }), [scrollToEnd]);

  const turns = useAssistantStore((s) => s.turns);
  const messagesLoading = useAssistantStore((s) => s.messagesLoading);
  const [editingTurnUuid, setEditingTurnUuid] = useState<string | null>(null);
  const [viewport, setViewport] = useState<HTMLDivElement | null>(null);
  const sending = useAssistantStore((s) => s.sending);
  const hasPendingQuestion = useAssistantStore((s) => Boolean(s.pendingQuestion));
  const hasQueuedMessages = useAssistantStore(hasActiveQueuedMessages);
  const startupFailure = useAssistantStore((s) => s.startupFailure);
  const entries = useAssistantStore((s) => s.entries);
  const historySeq = useAssistantStore((s) => s.historySeq);

  useKeepCodeBlockFocus(viewport);
  useEffect(preloadStreamMarkdown, []);

  const running = useAssistantStore(s => s.sessionStatus === "running");
  const hasDraft = useAssistantStore(s => s.draftTurn !== null);
  const active = sending || running;
  const keepTailOpen = running || hasDraft;
  const [expandedWorkGroups, setExpandedWorkGroups] = useState<ReadonlySet<string>>(() => new Set());
  const setGroupOpen = useCallback((key: string, open: boolean) => {
    setExpandedWorkGroups(previous => {
      const next = new Set(previous);
      if (open) next.add(key);
      else next.delete(key);
      return next;
    });
  }, []);

  const arrived = useMemo(() => arrivedFailures(entries, historySeq), [entries, historySeq]);
  const committed = useMemo(
    () => splitCommittedRows(turns, arrived, keepTailOpen),
    [turns, arrived, keepTailOpen],
  );
  const clockAnchor = sending && !running ? null : committed.anchor;
  const { startedAtMs, settledDurations } = useRunClock(active, clockAnchor);
  const handleCancelEdit = useCallback(() => setEditingTurnUuid(null), []);

  const hasVisibleCommitted = committed.frozen.length > 0 || committed.tail.length > 0 || committed.interrupt;
  if (!hasVisibleCommitted && !active && !hasDraft && !startupFailure) {
    return messagesLoading ? <AgentTranscriptSkeleton /> : <AgentEmptyState />;
  }

  return (
    <MessageScroller className="min-h-0 flex-1">
      <MessageScrollerViewport ref={setViewport} aria-label={t("chat_transcript_label")}>
        <MessageScrollerContent>
          <CodeBlockFocusDelegatedContext.Provider value={true}>
            <ArrivedFailuresContext.Provider value={arrived}>
              <MessageListRows
                committed={committed}
                active={active}
                startedAtMs={startedAtMs}
                settledDurations={settledDurations}
                expandedWorkGroups={expandedWorkGroups}
                setGroupOpen={setGroupOpen}
                editingTurnUuid={editingTurnUuid}
                sending={sending}
                hasPendingQuestion={hasPendingQuestion}
                hasQueuedMessages={hasQueuedMessages}
                onStartEdit={setEditingTurnUuid}
                onCancelEdit={handleCancelEdit}
                onSubmitEdit={onSubmitEdit}
              />
            </ArrivedFailuresContext.Provider>
            {startupFailure && (
              <MessageScrollerItem messageId="startup-failure" className="pb-4">
                <AgentFailureCard failure={startupFailure} announce onRetry={onRetryStartup} />
              </MessageScrollerItem>
            )}
          </CodeBlockFocusDelegatedContext.Provider>
        </MessageScrollerContent>
      </MessageScrollerViewport>
      <MessageScrollerButton />
    </MessageScroller>
  );
}

function arrivedFailures(entries: TimelineEntry[], historySeq: number | null): ReadonlySet<string> {
  const uuids = new Set<string>();
  if (historySeq === null) return uuids;
  for (let i = entries.length - 1; i >= 0 && entries[i].seq > historySeq; i -= 1) {
    const entry = entries[i];
    if (entry.type === "system" && entry.subtype === "agent_turn_failure" && entry.uuid) uuids.add(entry.uuid);
  }
  return uuids;
}
