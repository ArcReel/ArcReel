import { memo, startTransition, useCallback, useEffect, useImperativeHandle, useLayoutEffect, useMemo, useRef, useState, type Ref, type UIEvent } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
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
import type { MessageAttachment, TimelineEntry } from "@/types";
import { AgentTranscriptSkeleton } from "../shared/StudioSkeleton";
import { AgentEmptyState } from "./AgentEmptyState";
import { AgentFailureCard } from "./AgentFailureCard";
import { ArrivedFailuresContext } from "./arrived-failures";
import { ContentBlockRenderer } from "./ContentBlockRenderer";
import { AssistantTextRow, MessageRow } from "./MessageRow";
import { CodeBlockFocusDelegatedContext, preloadStreamMarkdown, useKeepCodeBlockFocus } from "./model/StreamMarkdown";
import { buildTimelineTail, splitCommittedRows, type CommittedTimeline, type TimelineRow } from "./model/timeline-rows";
import { canEditUserTurn } from "./model/utils";
import { ThinkingTimelineRow, TimelineWorkRow, WorkingTimelineRow } from "./TimelineWorkRows";

const INITIAL_VISIBLE_FROZEN_ROWS = 36;
const LOAD_MORE_FROZEN_STEP = 36;
const LOAD_MORE_SCROLL_THRESHOLD_PX = 80;
const SCROLL_AWAY_THRESHOLD_PX = 8;
const EMPTY_ARRIVED: ReadonlySet<string> = new Set();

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

const spacing = { work: "pb-1", tight: "pb-2", turn: "pb-4" };

function sameTimelineRow(a: TimelineRow, b: TimelineRow): boolean {
  if (a === b) return true;
  if (a.kind !== b.kind || a.key !== b.key || a.spacing !== b.spacing) return false;
  switch (a.kind) {
    case "user":
      return b.kind === "user" && a.turn === b.turn;
    case "assistant-text":
      return (
        b.kind === "assistant-text" &&
        a.block === b.block &&
        a.streaming === b.streaming &&
        a.showActions === b.showActions &&
        a.copyText === b.copyText &&
        a.timestamp === b.timestamp
      );
    case "working":
      return b.kind === "working" && a.startedAtMs === b.startedAtMs;
    case "thinking":
      return true;
    case "work-single":
      return (
        b.kind === "work-single" &&
        a.item.block === b.item.block &&
        a.item.index === b.item.index &&
        a.editReceipt === b.editReceipt
      );
    case "turn-fold":
    case "work-group":
    case "work-live": {
      if (b.kind !== a.kind || a.groupKey !== b.groupKey || a.items.length !== b.items.length) return false;
      if (a.kind === "turn-fold" && b.kind === "turn-fold") {
        if (a.hasError !== b.hasError || a.durationMs !== b.durationMs || a.timestamp !== b.timestamp || a.anchor !== b.anchor) {
          return false;
        }
      } else if (a.kind === "work-group" && b.kind === "work-group") {
        if (a.hasError !== b.hasError) return false;
      } else if (a.kind === "work-live" && b.kind === "work-live") {
        if (a.streaming !== b.streaming || a.currentItem.block !== b.currentItem.block) return false;
      }
      for (let i = 0; i < a.items.length; i += 1) {
        if (a.items[i].block !== b.items[i].block || a.items[i].index !== b.items[i].index) return false;
      }
      if (a.editReceipts.length !== b.editReceipts.length) return false;
      for (let i = 0; i < a.editReceipts.length; i += 1) {
        if (a.editReceipts[i].revision !== b.editReceipts[i].revision || a.editReceipts[i].script !== b.editReceipts[i].script) {
          return false;
        }
      }
      return true;
    }
    case "system":
      return b.kind === "system" && a.block === b.block && a.index === b.index && a.announce === b.announce;
    case "subagent":
      return b.kind === "subagent" && a.block === b.block && a.index === b.index;
    case "inline-block":
      return b.kind === "inline-block" && a.block === b.block && a.index === b.index && a.streaming === b.streaming;
  }
}

interface TimelineRowItemProps {
  row: TimelineRow;
  open: boolean;
  observedMs?: number;
  editable: boolean;
  editing: boolean;
  submitting: boolean;
  onToggleGroup: (key: string, open: boolean) => void;
  onStartEdit: (turnUuid: string) => void;
  onCancelEdit: () => void;
  onSubmitEdit?: (turnUuid: string, text: string, files: MessageAttachment[]) => void;
}

const TimelineRowItem = memo(
  function TimelineRowItem({
    row,
    open,
    observedMs,
    editable,
    editing,
    submitting,
    onToggleGroup,
    onStartEdit,
    onCancelEdit,
    onSubmitEdit,
  }: TimelineRowItemProps) {
    let content: React.ReactNode;
    switch (row.kind) {
      case "user":
        content = (
          <MessageRow
            turn={row.turn}
            editable={editable}
            editing={editing}
            submitting={submitting}
            onStartEdit={onStartEdit}
            onCancelEdit={onCancelEdit}
            onSubmitEdit={onSubmitEdit}
          />
        );
        break;
      case "assistant-text":
        content = <AssistantTextRow row={row} />;
        break;
      case "working":
        content = <WorkingTimelineRow startedAtMs={row.startedAtMs} />;
        break;
      case "thinking":
        content = <ThinkingTimelineRow />;
        break;
      case "turn-fold":
      case "work-single":
      case "work-live":
      case "work-group": {
        const groupKey = row.kind === "work-single" ? row.key : row.groupKey;
        content = (
          <TimelineWorkRow
            row={row}
            observedMs={observedMs}
            open={open}
            groupKey={groupKey}
            onToggleOpen={onToggleGroup}
          />
        );
        break;
      }
      case "system":
        content = <ContentBlockRenderer block={row.block} index={row.index} announce={row.announce} />;
        break;
      case "subagent":
        content = <ContentBlockRenderer block={row.block} index={row.index} />;
        break;
      case "inline-block":
        content = <ContentBlockRenderer block={row.block} index={row.index} streaming={row.streaming} />;
        break;
    }

    return (
      <MessageScrollerItem messageId={row.key} className={spacing[row.spacing]}>
        {content}
      </MessageScrollerItem>
    );
  },
  (prev, next) =>
    prev.open === next.open &&
    prev.observedMs === next.observedMs &&
    prev.editable === next.editable &&
    prev.editing === next.editing &&
    prev.submitting === next.submitting &&
    prev.onToggleGroup === next.onToggleGroup &&
    prev.onStartEdit === next.onStartEdit &&
    prev.onCancelEdit === next.onCancelEdit &&
    prev.onSubmitEdit === next.onSubmitEdit &&
    sameTimelineRow(prev.row, next.row),
);

interface MessageListRowsProps {
  committed: CommittedTimeline;
  visibleFrozen: readonly TimelineRow[];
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

function buildRowElement(
  row: TimelineRow,
  {
    settledDurations,
    expandedWorkGroups,
    setGroupOpen,
    editingTurnUuid,
    sending,
    hasPendingQuestion,
    hasQueuedMessages,
    onStartEdit,
    onCancelEdit,
    onSubmitEdit,
  }: Pick<
    MessageListRowsProps,
    | "settledDurations"
    | "expandedWorkGroups"
    | "setGroupOpen"
    | "editingTurnUuid"
    | "sending"
    | "hasPendingQuestion"
    | "hasQueuedMessages"
    | "onStartEdit"
    | "onCancelEdit"
    | "onSubmitEdit"
  >,
) {
  let open = false;
  let observedMs: number | undefined;
  let editable = false;
  let editing = false;
  let submitting = false;

  if (row.kind === "user") {
    editing = Boolean(row.turn.uuid) && row.turn.uuid === editingTurnUuid;
    editable =
      Boolean(onSubmitEdit) &&
      canEditUserTurn(row.turn, {
        hasPendingQuestion,
        isSending: sending,
        hasQueuedMessages,
      });
    submitting = editing && sending;
  } else if (
    row.kind === "turn-fold" ||
    row.kind === "work-single" ||
    row.kind === "work-live" ||
    row.kind === "work-group"
  ) {
    const groupKey = row.kind === "work-single" ? row.key : row.groupKey;
    open = expandedWorkGroups.has(groupKey);
    if (row.kind === "turn-fold") {
      observedMs = settledDurations[row.anchor];
    }
  }

  return (
    <TimelineRowItem
      key={row.key}
      row={row}
      open={open}
      observedMs={observedMs}
      editable={editable}
      editing={editing}
      submitting={submitting}
      onToggleGroup={setGroupOpen}
      onStartEdit={onStartEdit}
      onCancelEdit={onCancelEdit}
      onSubmitEdit={onSubmitEdit}
    />
  );
}

const MessageListRows = memo(MessageListRowsBody);

function MessageListRowsBody({
  committed,
  visibleFrozen,
  active,
  startedAtMs,
  settledDurations,
  expandedWorkGroups,
  setGroupOpen,
  editingTurnUuid,
  sending,
  hasPendingQuestion,
  hasQueuedMessages,
  onStartEdit,
  onCancelEdit,
  onSubmitEdit,
}: MessageListRowsProps) {
  const draftTurn = useAssistantStore((s) => s.draftTurn);
  const frozenRows = useMemo(
    () =>
      visibleFrozen.map((item) =>
        buildRowElement(item, {
          settledDurations,
          expandedWorkGroups,
          setGroupOpen,
          editingTurnUuid,
          sending,
          hasPendingQuestion,
          hasQueuedMessages,
          onStartEdit,
          onCancelEdit,
          onSubmitEdit,
        }),
      ),
    [
      visibleFrozen,
      settledDurations,
      expandedWorkGroups,
      setGroupOpen,
      editingTurnUuid,
      sending,
      hasPendingQuestion,
      hasQueuedMessages,
      onStartEdit,
      onCancelEdit,
      onSubmitEdit,
    ],
  );
  const tailItems = useMemo(
    () => buildTimelineTail(committed, draftTurn, { active, startedAtMs }),
    [committed, draftTurn, active, startedAtMs],
  );
  // Keep one keyed sibling list when a reply moves from the tail into history.
  return frozenRows.concat(
    tailItems.map((item) =>
      buildRowElement(item, {
        settledDurations,
        expandedWorkGroups,
        setGroupOpen,
        editingTurnUuid,
        sending,
        hasPendingQuestion,
        hasQueuedMessages,
        onStartEdit,
        onCancelEdit,
        onSubmitEdit,
      }),
    ),
  );
}

function useRunClock(active: boolean, anchor: string | null) {
  const [run, setRun] = useState<{ anchor: string | null; startedAtMs: number } | null>(
    () => (active ? { anchor, startedAtMs: Date.now() } : null),
  );
  const [settledDurations, setSettledDurations] = useState<Record<string, number>>({});
  if (active) {
    if (!run) {
      setRun(() => ({ anchor, startedAtMs: Date.now() }));
    } else if (run.anchor !== anchor) {
      if (run.anchor !== null) {
        const previousAnchor = run.anchor;
        setSettledDurations((previous) => ({ ...previous, [previousAnchor]: Date.now() - run.startedAtMs }));
      }
      setRun((previous) => ({
        anchor,
        startedAtMs: previous?.anchor === null ? previous.startedAtMs : Date.now(),
      }));
    }
  } else if (run) {
    if (run.anchor !== null) {
      const previousAnchor = run.anchor;
      setSettledDurations((previous) => ({ ...previous, [previousAnchor]: Date.now() - run.startedAtMs }));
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
  const viewportRef = useRef<HTMLDivElement | null>(null);
  const bindViewport = useCallback((node: HTMLDivElement | null) => {
    viewportRef.current = node;
    setViewport(node);
  }, []);
  const sending = useAssistantStore((s) => s.sending);
  const hasPendingQuestion = useAssistantStore((s) => Boolean(s.pendingQuestion));
  const hasQueuedMessages = useAssistantStore(hasActiveQueuedMessages);
  const startupFailure = useAssistantStore((s) => s.startupFailure);
  const entries = useAssistantStore((s) => s.entries);
  const historySeq = useAssistantStore((s) => s.historySeq);

  useKeepCodeBlockFocus(viewport);
  useEffect(preloadStreamMarkdown, []);

  const running = useAssistantStore((s) => s.sessionStatus === "running");
  const hasDraft = useAssistantStore((s) => s.draftTurn !== null);
  const active = sending || running;
  const keepTailOpen = running || hasDraft;
  const [expandedWorkGroups, setExpandedWorkGroups] = useState<ReadonlySet<string>>(() => new Set());
  const setGroupOpen = useCallback((key: string, open: boolean) => {
    setExpandedWorkGroups((previous) => {
      if (previous.has(key) === open) return previous;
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

  // Render the recent tail window initially so long transcripts don't mount tens of thousands
  // of DOM nodes on open; scrolling near the top seamlessly prepends older rows with scroll anchor preservation.
  // When the user scrolls away from the bottom or actively edits a message, pin the window start by row key
  // so newly committed replies never shift the reading anchor or unmount an open MessageEditor.
  const [extraLoaded, setExtraLoaded] = useState(0);
  const [pinnedStartKey, setPinnedStartKey] = useState<string | null>(null);

  const editingRowIndex = useMemo(() => {
    if (!editingTurnUuid) return -1;
    return committed.frozen.findIndex((row) => row.kind === "user" && row.turn.uuid === editingTurnUuid);
  }, [committed.frozen, editingTurnUuid]);

  const tailStart = Math.max(0, committed.frozen.length - (INITIAL_VISIBLE_FROZEN_ROWS + extraLoaded));
  const pinnedIdx = useMemo(
    () => (pinnedStartKey ? committed.frozen.findIndex((row) => row.key === pinnedStartKey) : -1),
    [committed.frozen, pinnedStartKey],
  );
  let visibleFrozenStart = pinnedIdx >= 0 ? Math.min(tailStart, pinnedIdx) : tailStart;
  if (editingRowIndex >= 0) {
    visibleFrozenStart = Math.min(visibleFrozenStart, editingRowIndex);
  }

  const visibleFrozen = useMemo(
    () => (visibleFrozenStart === 0 ? committed.frozen : committed.frozen.slice(visibleFrozenStart)),
    [committed.frozen, visibleFrozenStart],
  );

  const windowMetaRef = useRef({ frozen: committed.frozen, start: visibleFrozenStart, editingTurnUuid });
  useLayoutEffect(() => {
    windowMetaRef.current = { frozen: committed.frozen, start: visibleFrozenStart, editingTurnUuid };
  });

  const prependAnchorHeightRef = useRef<number | null>(null);
  const loadEarlier = useCallback(() => {
    const node = viewportRef.current;
    if (node && prependAnchorHeightRef.current === null) {
      prependAnchorHeightRef.current = node.scrollHeight;
    }
    const { frozen, start } = windowMetaRef.current;
    const nextStart = Math.max(0, start - LOAD_MORE_FROZEN_STEP);
    const nextPinKey = frozen[nextStart]?.key ?? null;
    startTransition(() => {
      setExtraLoaded((n) => n + LOAD_MORE_FROZEN_STEP);
      if (nextPinKey) setPinnedStartKey(nextPinKey);
    });
  }, []);

  useLayoutEffect(() => {
    const previousHeight = prependAnchorHeightRef.current;
    const node = viewportRef.current;
    if (previousHeight === null || !node) return;
    prependAnchorHeightRef.current = null;
    const delta = node.scrollHeight - previousHeight;
    if (delta > 0) node.scrollTop += delta;
  }, [visibleFrozenStart]);

  const handleViewportScroll = useCallback(
    (event: UIEvent<HTMLDivElement>) => {
      const node = event.currentTarget;
      const { frozen, start, editingTurnUuid: activeEdit } = windowMetaRef.current;
      const awayFromBottom = node.scrollHeight - node.scrollTop - node.clientHeight > SCROLL_AWAY_THRESHOLD_PX;
      if (awayFromBottom) {
        const currentAnchorKey = frozen[start]?.key ?? null;
        if (currentAnchorKey) {
          setPinnedStartKey((prev) => prev ?? currentAnchorKey);
        }
      } else if (!activeEdit) {
        setPinnedStartKey((prev) => (prev === null ? prev : null));
      }
      if (start <= 0 || prependAnchorHeightRef.current !== null) return;
      if (node.scrollHeight <= node.clientHeight) return;
      if (node.scrollTop < LOAD_MORE_SCROLL_THRESHOLD_PX) {
        loadEarlier();
      }
    },
    [loadEarlier],
  );

  const clockAnchor = sending && !running ? null : committed.anchor;
  const { startedAtMs, settledDurations } = useRunClock(active, clockAnchor);
  const handleStartEdit = useCallback((turnUuid: string) => {
    const { frozen, start } = windowMetaRef.current;
    const currentAnchorKey = frozen[start]?.key ?? null;
    if (currentAnchorKey) {
      setPinnedStartKey((prev) => prev ?? currentAnchorKey);
    }
    setEditingTurnUuid(turnUuid);
  }, []);
  const handleCancelEdit = useCallback(() => {
    setEditingTurnUuid(null);
    const node = viewportRef.current;
    const awayFromBottom = node
      ? node.scrollHeight - node.scrollTop - node.clientHeight > SCROLL_AWAY_THRESHOLD_PX
      : false;
    if (!awayFromBottom) {
      setPinnedStartKey(null);
    }
  }, []);

  const hasVisibleCommitted = committed.frozen.length > 0 || committed.tail.length > 0 || committed.interrupt;
  if (!hasVisibleCommitted && !active && !hasDraft && !startupFailure) {
    return messagesLoading ? <AgentTranscriptSkeleton /> : <AgentEmptyState />;
  }

  return (
    <MessageScroller className="min-h-0 flex-1">
      <MessageScrollerViewport ref={bindViewport} aria-label={t("chat_transcript_label")} onScroll={handleViewportScroll}>
        <MessageScrollerContent>
          {visibleFrozenStart > 0 && (
            <div className="flex justify-center pb-3">
              <Button
                type="button"
                variant="ghost"
                size="xs"
                data-testid="agent-load-earlier"
                onClick={loadEarlier}
              >
                {t("chat_load_earlier", { count: visibleFrozenStart })}
              </Button>
            </div>
          )}
          <CodeBlockFocusDelegatedContext.Provider value={true}>
            <ArrivedFailuresContext.Provider value={arrived}>
              <MessageListRows
                committed={committed}
                visibleFrozen={visibleFrozen}
                active={active}
                startedAtMs={startedAtMs}
                settledDurations={settledDurations}
                expandedWorkGroups={expandedWorkGroups}
                setGroupOpen={setGroupOpen}
                editingTurnUuid={editingTurnUuid}
                sending={sending}
                hasPendingQuestion={hasPendingQuestion}
                hasQueuedMessages={hasQueuedMessages}
                onStartEdit={handleStartEdit}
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
  if (historySeq === null) return EMPTY_ARRIVED;
  let uuids: Set<string> | null = null;
  for (let i = entries.length - 1; i >= 0 && entries[i].seq > historySeq; i -= 1) {
    const entry = entries[i];
    if (entry.type === "system" && entry.subtype === "agent_turn_failure" && entry.uuid) {
      uuids ??= new Set();
      uuids.add(entry.uuid);
    }
  }
  return uuids ?? EMPTY_ARRIVED;
}
