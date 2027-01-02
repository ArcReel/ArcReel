import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { ArrowDown, ArrowUp, CircleAlert, Clock, Pencil, Trash2 } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { Button } from "@/components/ui/button";
import { useAssistantStore } from "@/stores/assistant-store";
import type { QueuedMessage, QueuedMessageAction } from "@/types";
import type { AssistantSessionApi } from "@/hooks/useAssistantSession";
import { messageFiles } from "@/api/agent";
import { MessageEditor } from "./MessageEditor";
import { voidCall } from "@/utils/async";
import { isCompactCommand } from "@/utils/agent/slash-commands";
import { dismissOnEscape, dismissOnFocusLeave, keepFocusInside } from "@/utils/inline-confirm";
import { ChatMedia } from "./ChatMedia";
import { turnImageAttachments, turnMediaAttachments, turnPlainText } from "./model/utils";


interface AgentQueuedTrayProps {
  onQueueAction: AssistantSessionApi["updateQueuedMessage"];
  questionPending: boolean;
  running: boolean;
  supportsSteer: boolean;
}

export function AgentQueuedTray(props: AgentQueuedTrayProps) {
  const { t } = useTranslation("dashboard");
  const messages = useAssistantStore((s) => s.queuedMessages);
  const listRef = useRef<HTMLUListElement>(null);
  const previousIdsRef = useRef<string[]>([]);

  useLayoutEffect(() => {
    const list = listRef.current;
    const ids = messages.map((message) => message.id);
    const previousIds = previousIdsRef.current;
    previousIdsRef.current = ids;
    if (!list || ids.length === 0) return;
    const last = list.lastElementChild;
    if (!previousIds.includes(ids[ids.length - 1])) {
      if (last instanceof HTMLElement) list.scrollTop = last.offsetTop + last.offsetHeight - list.clientHeight;
    } else if (ids[0] !== previousIds[0] && previousIds[0] !== undefined && ids.includes(previousIds[0])) {
      list.scrollTop = 0;
    }
  }, [messages]);

  if (messages.length === 0) return null;
  const pending = messages.filter((message) => message.state === "queued");

  return (
    <>
      {messages.some((message) => message.state === "unknown") && (
        <p className="flex items-start gap-1.5 text-xs text-warn">
          <CircleAlert aria-hidden className="size-3.5 shrink-0" />
          {t("queued_message_unknown_notice")}
        </p>
      )}
      <ul
        ref={listRef}
        aria-label={t("queued_messages_label")}
        // oxlint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- 只读的滚动区域需要键盘聚焦才能滚动
        tabIndex={0}
        className={cn(
          "surface-well relative flex flex-col gap-1 overflow-y-auto rounded-xl p-1 outline-none focus-visible:ring-3 focus-visible:ring-ring/50",
          props.questionPending ? "max-h-[15cqh]" : "max-h-[30cqh]",
        )}
      >
        {messages.map((message) => (
          <QueuedMessageItem key={message.id} message={message} index={pending.indexOf(message)} count={pending.length} {...props} />
        ))}
      </ul>
    </>
  );
}

function QueuedMessageItem({
  message,
  index,
  count,
  onQueueAction,
  questionPending,
  running,
  supportsSteer,
}: { message: QueuedMessage; index: number; count: number } & AgentQueuedTrayProps) {
  const { t } = useTranslation("dashboard");
  const interrupting = useAssistantStore((s) => s.interrupting);
  const [deleteTarget, setDeleteTarget] = useState<QueuedMessage | null>(null);
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState<QueuedMessage | null>(null);
  const act = (action: QueuedMessageAction, target = editing ?? message) => {
    setBusy(true);
    voidCall(onQueueAction(target, action).then((ok) => {
      if (ok) setEditing(null);
    }).finally(() => setBusy(false)));
  };
  const pending = message.state === "queued";
  const text = turnPlainText({ type: "user", content: message.content }).trim();
  const media = turnMediaAttachments({ type: "user", content: message.content });
  const imageCount = message.content.filter((block) => block.type === "image").length;
  const engineKind = useAssistantStore((s) => s.sessionConfig?.engine_kind);
  const mustWait = running && imageCount === 0 && !media.length && isCompactCommand(text, engineKind);
  const confirmingDelete = pending && deleteTarget?.revision === message.revision;
  const deleteRef = useRef<HTMLButtonElement>(null);
  const cancelDeleteRef = useRef<HTMLButtonElement>(null);
  const returnFocusRef = useRef(false);
  useEffect(() => {
    if (confirmingDelete) {
      if (!busy) cancelDeleteRef.current?.focus();
    } else if (returnFocusRef.current) {
      returnFocusRef.current = false;
      deleteRef.current?.focus();
    }
  }, [confirmingDelete, busy]);
  const dismissDelete = (returnFocus: boolean) => {
    if (busy) return;
    returnFocusRef.current = returnFocus;
    setDeleteTarget(null);
  };
  if (editing && pending) {
    const turn = { type: "user" as const, content: editing.content };
    return (
      <li>
        <MessageEditor
          queued
          initialText={turnPlainText(turn)}
          initialSkillRefs={editing.skill_refs}
          initialImages={turnImageAttachments(turn)}
          initialMedia={turnMediaAttachments(turn)}
          submitting={busy}
          canSubmit={editing.revision === message.revision}
          onSubmit={(text, files, skill_refs) => act({ text, ...(skill_refs ? { skill_refs } : {}), ...messageFiles(files) })}
          onCancel={() => setEditing(null)}
        />
        {editing.revision !== message.revision && <p role="alert" className="text-xs text-warn">{t("queued_message_changed")}</p>}
      </li>
    );
  }
  return (
    <li className="flex flex-wrap items-start gap-2 rounded-lg bg-card px-2.5 py-1.5 text-xs">
      {pending && <span className="sr-only">{t("queued_message_state_queued")}</span>}
      <Clock aria-hidden className="mt-0.5 size-3.5 shrink-0 text-muted-foreground" />
      <div className="min-w-20 flex-1">
        {message.skill_invalid && <p role="alert" className="text-warn">{t("queued_skill_invalid")}</p>}
        {text && <p className="line-clamp-2 whitespace-pre-wrap break-words">{text}</p>}
        <ChatMedia media={media} />
        {imageCount > 0 && <p className="text-muted-foreground">{t("queued_message_images", { count: imageCount })}</p>}
      </div>
      {confirmingDelete ? (
        <div
          role="group"
          aria-label={t("queued_message_delete_prompt")}
          className="-my-0.5 flex min-w-0 flex-wrap items-center justify-end gap-1"
          onBlur={(event) => dismissOnFocusLeave(event, dismissDelete)}
          onPointerDown={keepFocusInside}
        >
          <span className="text-muted-foreground">{t("queued_message_delete_prompt")}</span>
          <Button variant="destructive" size="xs" disabled={busy} onKeyDown={(event) => dismissOnEscape(event, dismissDelete)} onClick={() => act("delete", deleteTarget)}>
            {t("queued_message_delete_confirm")}
          </Button>
          <Button
            ref={cancelDeleteRef}
            variant="outline"
            size="xs"
            disabled={busy}
            onKeyDown={(event) => dismissOnEscape(event, dismissDelete)}
            onClick={() => dismissDelete(true)}
          >
            {t("cancel")}
          </Button>
        </div>
      ) : (
        <>
          <div className="-my-0.5 flex max-w-full flex-wrap items-center justify-end gap-0.5">
            {pending ? (
              <>
                {index > 0 && (
                  <Button variant="ghost" size="icon-xs" disabled={busy} onClick={() => act({ position: index - 1 })} aria-label={t("queued_message_up")}>
                    <ArrowUp aria-hidden />
                  </Button>
                )}
                {index < count - 1 && (
                  <Button variant="ghost" size="icon-xs" disabled={busy} onClick={() => act({ position: index + 1 })} aria-label={t("queued_message_down")}>
                    <ArrowDown aria-hidden />
                  </Button>
                )}
                <Button variant="ghost" size="icon-xs" disabled={busy} onClick={() => setEditing(message)} aria-label={t("queued_message_edit")}>
                  <Pencil aria-hidden />
                </Button>
                <Button ref={deleteRef} variant="ghost" size="icon-xs" disabled={busy} onClick={() => setDeleteTarget(message)} aria-label={t("queued_message_delete")}>
                  <Trash2 aria-hidden />
                </Button>
                {!questionPending && !mustWait && (
                  <Button variant="outline" size="xs" disabled={busy || interrupting} onClick={() => act("send")}>
                    {t(!running ? "queued_message_send_now" : supportsSteer ? "queued_message_steer" : "queued_message_next")}
                  </Button>
                )}
              </>
            ) : <span className="text-muted-foreground">{t(`queued_message_state_${message.state}`)}</span>}
          </div>
        </>
      )}
    </li>
  );
}
