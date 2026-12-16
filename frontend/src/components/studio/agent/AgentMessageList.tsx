import { useState, useImperativeHandle, useMemo, type Ref } from "react";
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
import { buildDisplayItems } from "./model/display-items";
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

function AgentMessageListBody({ ref, onSubmitEdit, onRetryStartup }: AgentMessageListProps) {
  const { t } = useTranslation("dashboard");
  const { scrollToEnd } = useMessageScroller();
  useImperativeHandle(ref, () => ({ scrollToEnd: () => void scrollToEnd() }), [scrollToEnd]);

  const turns = useAssistantStore((s) => s.turns);
  const draftTurn = useAssistantStore((s) => s.draftTurn);
  const messagesLoading = useAssistantStore((s) => s.messagesLoading);
  const [editingTurnUuid, setEditingTurnUuid] = useState<string | null>(null);
  const sending = useAssistantStore((s) => s.sending);
  const hasPendingQuestion = useAssistantStore((s) => Boolean(s.pendingQuestion));
  const hasQueuedMessages = useAssistantStore(hasActiveQueuedMessages);
  const startupFailure = useAssistantStore((s) => s.startupFailure);
  const entries = useAssistantStore((s) => s.entries);
  const historySeq = useAssistantStore((s) => s.historySeq);

  const items = useMemo(() => buildDisplayItems(turns, draftTurn), [turns, draftTurn]);
  const arrived = useMemo(() => arrivedFailures(entries, historySeq), [entries, historySeq]);

  if (items.length === 0 && !startupFailure) {
    return messagesLoading ? <AgentTranscriptSkeleton /> : <AgentEmptyState />;
  }

  return (
    <MessageScroller className="min-h-0 flex-1">
      <MessageScrollerViewport aria-label={t("chat_transcript_label")}>
        <MessageScrollerContent>
          <ArrivedFailuresContext.Provider value={arrived}>
            {items.map(({ key, turn, streaming }) => (
              <MessageScrollerItem key={key} messageId={key}>
                <MessageRow
                  turn={turn}
                  streaming={streaming}
                  announce={turn.uuid !== undefined && arrived.has(turn.uuid)}
                  editable={
                    Boolean(onSubmitEdit) &&
                    canEditUserTurn(turn, { hasPendingQuestion, isSending: sending, hasQueuedMessages })
                  }
                  editing={Boolean(turn.uuid) && turn.uuid === editingTurnUuid}
                  submitting={sending}
                  onStartEdit={setEditingTurnUuid}
                  onCancelEdit={() => setEditingTurnUuid(null)}
                  onSubmitEdit={onSubmitEdit}
                />
              </MessageScrollerItem>
            ))}
          </ArrivedFailuresContext.Provider>
          {startupFailure && (
            <MessageScrollerItem messageId="startup-failure">
              <AgentFailureCard failure={startupFailure} announce onRetry={onRetryStartup} />
            </MessageScrollerItem>
          )}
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
