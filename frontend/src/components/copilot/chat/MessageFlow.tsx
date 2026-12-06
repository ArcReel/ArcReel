import { useImperativeHandle, useMemo, type Ref } from "react";
import { Bot } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { ImagePayload, TimelineEntry } from "@/types";
import { Empty, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from "@/components/ui/empty";
import {
  MessageScroller,
  MessageScrollerButton,
  MessageScrollerContent,
  MessageScrollerItem,
  MessageScrollerProvider,
  MessageScrollerViewport,
  useMessageScroller,
} from "@/components/ui/message-scroller";
import { useAssistantStore } from "@/stores/assistant-store";
import { AgentFailureCard } from "./AgentFailureCard";
import { ArrivedFailuresContext } from "./arrived-failures";
import { buildDisplayItems } from "./display-items";
import { MessageRow } from "./MessageRow";
import { canEditUserTurn } from "./utils";


export interface MessageFlowHandle {
  scrollToEnd: () => void;
}

interface MessageFlowProps {
  ref?: Ref<MessageFlowHandle>;
  onSubmitEdit?: (turnUuid: string, text: string, images: ImagePayload[]) => void;
  onRetryStartup?: () => void;
}

export function MessageFlow(props: MessageFlowProps) {
  return (
    <MessageScrollerProvider autoScroll defaultScrollPosition="end">
      <MessageFlowBody {...props} />
    </MessageScrollerProvider>
  );
}

function MessageFlowBody({ ref, onSubmitEdit, onRetryStartup }: MessageFlowProps) {
  const { t } = useTranslation("dashboard");
  const { scrollToEnd } = useMessageScroller();
  useImperativeHandle(ref, () => ({ scrollToEnd: () => void scrollToEnd() }), [scrollToEnd]);

  const turns = useAssistantStore((s) => s.turns);
  const draftTurn = useAssistantStore((s) => s.draftTurn);
  const messagesLoading = useAssistantStore((s) => s.messagesLoading);
  const editingTurnUuid = useAssistantStore((s) => s.editingTurnUuid);
  const setEditingTurnUuid = useAssistantStore((s) => s.setEditingTurnUuid);
  const sending = useAssistantStore((s) => s.sending);
  const sessionStatus = useAssistantStore((s) => s.sessionStatus);
  const hasPendingQuestion = useAssistantStore((s) => Boolean(s.pendingQuestion));
  const hasQueuedMessages = useAssistantStore((s) => s.queuedMessages.length > 0);
  const startupFailure = useAssistantStore((s) => s.startupFailure);
  const entries = useAssistantStore((s) => s.entries);
  const historySeq = useAssistantStore((s) => s.historySeq);

  const items = useMemo(() => buildDisplayItems(turns, draftTurn), [turns, draftTurn]);
  const arrived = useMemo(() => arrivedFailures(entries, historySeq), [entries, historySeq]);

  if (items.length === 0 && !startupFailure) {
    if (messagesLoading) return <div className="min-h-0 flex-1" />;
    return (
      <Empty className="min-h-0 flex-1">
        <EmptyHeader>
          <EmptyMedia variant="icon">
            <Bot aria-hidden />
          </EmptyMedia>
          <EmptyTitle>{t("start_chat_hint")}</EmptyTitle>
          <EmptyDescription>{t("quick_skill_hint")}</EmptyDescription>
        </EmptyHeader>
      </Empty>
    );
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
                    canEditUserTurn(turn, { sessionStatus, hasPendingQuestion, isSending: sending, hasQueuedMessages })
                  }
                  editing={Boolean(turn.uuid) && turn.uuid === editingTurnUuid}
                  submitting={sending}
                  onStartEdit={setEditingTurnUuid}
                  onCancelEdit={() => setEditingTurnUuid(null)}
                  onSubmitEdit={onSubmitEdit ?? (() => {})}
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
