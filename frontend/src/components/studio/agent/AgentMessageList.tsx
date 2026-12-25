import { memo, useCallback, useState, useImperativeHandle, useMemo, type Ref } from "react";
import { AgentEmptyState } from "./AgentEmptyState";
import { useTranslation } from "react-i18next";
import type { ImagePayload, TimelineEntry } from "@/types";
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
import {
  buildTailDisplayItems,
  draftContainsPlan,
  splitCommittedDisplayItems,
  type DisplayItem,
} from "./model/display-items";
import { CodeBlockFocusDelegatedContext, useKeepCodeBlockFocus } from "./model/StreamMarkdown";
import { MessageRow } from "./MessageRow";
import { canEditUserTurn } from "./model/utils";


export interface AgentMessageListHandle {
  scrollToEnd: () => void;
}

interface AgentMessageListProps {
  ref?: Ref<AgentMessageListHandle>;
  onSubmitEdit?: (turnUuid: string, text: string, images: ImagePayload[]) => void;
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
  arrived: ReadonlySet<string>;
  editingTurnUuid: string | null;
  sending: boolean;
  hasPendingQuestion: boolean;
  hasQueuedMessages: boolean;
  onStartEdit: (turnUuid: string) => void;
  onCancelEdit: () => void;
  onSubmitEdit?: (turnUuid: string, text: string, images: ImagePayload[]) => void;
}

interface CommittedMessageListProps extends MessageListRowsProps {
  items: DisplayItem[];
}

const CommittedMessageList = memo(function CommittedMessageList({
  items,
  arrived,
  editingTurnUuid,
  sending,
  hasPendingQuestion,
  hasQueuedMessages,
  onStartEdit,
  onCancelEdit,
  onSubmitEdit,
}: CommittedMessageListProps) {
  return (
    <>
      {items.map(({ key, turn, streaming }) => {
        const isEditing = Boolean(turn.uuid) && turn.uuid === editingTurnUuid;
        return (
          <MessageScrollerItem key={key} messageId={key}>
            <MessageRow
              turn={turn}
              streaming={streaming}
              announce={turn.uuid !== undefined && arrived.has(turn.uuid)}
              editable={
                Boolean(onSubmitEdit) &&
                canEditUserTurn(turn, { hasPendingQuestion, isSending: sending, hasQueuedMessages })
              }
              editing={isEditing}
              submitting={isEditing && sending}
              onStartEdit={onStartEdit}
              onCancelEdit={onCancelEdit}
              onSubmitEdit={onSubmitEdit}
            />
          </MessageScrollerItem>
        );
      })}
    </>
  );
});

interface DraftMessageRowProps extends MessageListRowsProps {
  tail: DisplayItem[];
  previousKey: string | undefined;
}

function DraftMessageRow({
  tail,
  previousKey,
  arrived,
  editingTurnUuid,
  sending,
  hasPendingQuestion,
  hasQueuedMessages,
  onStartEdit,
  onCancelEdit,
  onSubmitEdit,
}: DraftMessageRowProps) {
  const draftTurn = useAssistantStore((s) => s.draftTurn);
  const items = useMemo(
    () => buildTailDisplayItems(tail, previousKey, draftTurn),
    [tail, previousKey, draftTurn],
  );
  if (items.length === 0) return null;
  return (
    <>
      {items.map(({ key, turn, streaming }) => {
        const isEditing = Boolean(turn.uuid) && turn.uuid === editingTurnUuid;
        return (
          <MessageScrollerItem key={key} messageId={key}>
            <MessageRow
              turn={turn}
              streaming={streaming}
              announce={turn.uuid !== undefined && arrived.has(turn.uuid)}
              editable={
                Boolean(onSubmitEdit) &&
                canEditUserTurn(turn, { hasPendingQuestion, isSending: sending, hasQueuedMessages })
              }
              editing={isEditing}
              submitting={isEditing && sending}
              onStartEdit={onStartEdit}
              onCancelEdit={onCancelEdit}
              onSubmitEdit={onSubmitEdit}
            />
          </MessageScrollerItem>
        );
      })}
    </>
  );
}

function AgentMessageListBody({ ref, onSubmitEdit, onRetryStartup }: AgentMessageListProps) {
  const { t } = useTranslation("dashboard");
  const { scrollToEnd } = useMessageScroller();
  useImperativeHandle(ref, () => ({ scrollToEnd: () => void scrollToEnd() }), [scrollToEnd]);

  const turns = useAssistantStore((s) => s.turns);
  const hasDraft = useAssistantStore((s) => s.draftTurn !== null);
  const draftHasPlan = useAssistantStore((s) => draftContainsPlan(s.draftTurn));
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

  const committed = useMemo(
    () => splitCommittedDisplayItems(turns, draftHasPlan),
    [turns, draftHasPlan],
  );
  const arrived = useMemo(() => arrivedFailures(entries, historySeq), [entries, historySeq]);
  const handleCancelEdit = useCallback(() => setEditingTurnUuid(null), []);

  const hasVisibleCommitted = committed.frozen.length > 0 || committed.tail.length > 0;
  if (!hasVisibleCommitted && !hasDraft && !startupFailure) {
    return messagesLoading ? <AgentTranscriptSkeleton /> : <AgentEmptyState />;
  }

  return (
    <MessageScroller className="min-h-0 flex-1">
      <MessageScrollerViewport ref={setViewport} aria-label={t("chat_transcript_label")}>
        <MessageScrollerContent>
          <CodeBlockFocusDelegatedContext.Provider value={true}>
            <ArrivedFailuresContext.Provider value={arrived}>
              <CommittedMessageList
                items={committed.frozen}
                arrived={arrived}
                editingTurnUuid={editingTurnUuid}
                sending={sending}
                hasPendingQuestion={hasPendingQuestion}
                hasQueuedMessages={hasQueuedMessages}
                onStartEdit={setEditingTurnUuid}
                onCancelEdit={handleCancelEdit}
                onSubmitEdit={onSubmitEdit}
              />
              <DraftMessageRow
                tail={committed.tail}
                previousKey={committed.previousKey}
                arrived={arrived}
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
              <MessageScrollerItem messageId="startup-failure">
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
