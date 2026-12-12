import { useCallback, useEffect, useImperativeHandle, useRef, useState, type ReactNode, type Ref } from "react";
import { ArrowUp, Loader2, Paperclip, Square, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import {
  Attachment,
  AttachmentAction,
  AttachmentActions,
  AttachmentContent,
  AttachmentGroup,
  AttachmentMedia,
  AttachmentTitle,
  AttachmentTrigger,
} from "@/components/ui/attachment";
import { InlineWarning } from "@/components/shared/InlineWarning";
import { Button } from "@/components/ui/button";
import { Dialog, DialogBody, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { InputGroup, InputGroupAddon, InputGroupButton, InputGroupTextarea } from "@/components/ui/input-group";
import {
  imagePayloadToAttachment,
  MAX_ATTACHED_IMAGES,
  useImageAttachments,
  type AttachedImage,
} from "@/hooks/useImageAttachments";
import { useAssistantStore } from "@/stores/assistant-store";
import type { AgentSessionConfigPatch, ContentBlock, QueuedMessageWithdrawal, SkillInfo } from "@/types";
import { voidCall } from "@/utils/async";
import { AgentSessionConfigBar } from "./AgentSessionConfigBar";
import { ContextUsageIndicator } from "./ContextUsageIndicator";
import { turnImageAttachments, turnPlainText } from "./chat/utils";
import { QueuedMessageTray } from "./QueuedMessageTray";
import { isCommittedSlashCommand, SlashCommandMenu, useSlashCommands } from "./SlashCommandMenu";

export interface AgentComposerHandle {
  send: () => void;
}

interface AgentComposerProps {
  ref?: Ref<AgentComposerHandle>;
  disabled: boolean;
  running: boolean;
  sending: boolean;
  supportsInterrupt?: boolean;
  supportsQueueWithdrawal?: boolean;
  placeholder: string;
  hidden?: boolean;
  onSend: (text: string, images?: AttachedImage[]) => Promise<boolean>;
  onInterrupt: () => void;
  onWithdrawQueued: (id: string, intent: QueuedMessageWithdrawal) => Promise<void>;
  onResendQueued: (id: string) => Promise<void>;
  onSendQueuedNow: (id: string) => Promise<void>;
  onSwitchConfig: (patch: AgentSessionConfigPatch) => Promise<boolean>;
  /** 输入框上方的附加行，如工作台的草稿引用。 */
  top?: ReactNode;
  /** 草稿归属（项目 + 会话）；给出时文字存进 assistant store，换 key 时就地载入该会话的草稿。 */
  draftKey?: string;
}

interface SlashToken {
  pos: number;
  end: number;
  filter: string;
}

function findSlashToken(value: string, cursor: number, skills: readonly SkillInfo[]): SlashToken | null {
  const before = value.slice(0, cursor);
  const pos = before.lastIndexOf("/");
  if (pos < 0) return null;
  const atBoundary = pos === 0 || /\s/.test(before[pos - 1]);
  const filter = before.slice(pos + 1);
  if (!atBoundary || /^\s|[\r\n]/.test(filter)) return null;
  if (isCommittedSlashCommand(filter, skills)) return null;
  const suffix = value.slice(cursor).match(/^\S* ?/);
  return { pos, end: cursor + (suffix?.[0].length ?? 0), filter };
}

function withoutSubmittedText(current: string, submitted: string): string {
  const sent = submitted.trimEnd();
  if (!current.startsWith(sent)) return current;
  const rest = current.slice(sent.length);
  return rest.trim() ? rest.trimStart() : "";
}


export function AgentComposer({
  ref,
  disabled,
  running,
  sending,
  supportsInterrupt = true,
  supportsQueueWithdrawal = true,
  placeholder,
  hidden,
  onSend,
  onInterrupt,
  onWithdrawQueued,
  onResendQueued,
  onSendQueuedNow,
  onSwitchConfig,
  top,
  draftKey,
}: AgentComposerProps) {
  const { t } = useTranslation("dashboard");
  const groupRef = useRef<HTMLDivElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const composingRef = useRef(false);
  const [text, setText] = useState(() => (draftKey ? (useAssistantStore.getState().composerDrafts[draftKey] ?? "") : ""));
  const [isDragOver, setIsDragOver] = useState(false);
  const [previewIndex, setPreviewIndex] = useState<number | null>(null);
  const [pickerOpen, setPickerOpen] = useState(false);

  const [slash, setSlash] = useState<SlashToken | null>(null);
  const [slashActive, setSlashActive] = useState<string | undefined>();
  const [slashListId, setSlashListId] = useState<string | undefined>();
  const [slashActiveId, setSlashActiveId] = useState<string | undefined>();
  const slashSkills = useSlashCommands(slash?.filter ?? null);
  const slashOpen = slashSkills.length > 0;
  const closeSlash = useCallback(() => {
    setSlash(null);
    setSlashActive(undefined);
  }, []);
  const handleSlashIds = useCallback((listId: string | undefined, activeId: string | undefined) => {
    setSlashListId(listId);
    setSlashActiveId(activeId);
  }, []);

  const {
    images,
    error: attachError,
    isReading,
    addFiles,
    appendImages,
    removeImage,
    removeImages,
    invalidatePendingTranscodes,
  } = useImageAttachments();
  // 换会话时就地换成该会话的草稿，不重挂输入框（附件区、斜杠菜单等状态跟着组件走）。
  // 附件属于原会话：已完成的移除，转码中的作废，免得解码完成后落进新会话。
  const [shownDraftKey, setShownDraftKey] = useState(draftKey);
  if (draftKey !== shownDraftKey) {
    setShownDraftKey(draftKey);
    setText(draftKey ? (useAssistantStore.getState().composerDrafts[draftKey] ?? "") : "");
    if (images.length > 0) removeImages(images.map((image) => image.id));
    invalidatePendingTranscodes();
  }
  const hasQueuedMessages = useAssistantStore((s) => s.queuedMessages.length > 0);
  const currentSessionId = useAssistantStore((s) => s.currentSessionId);
  const sessionConfig = useAssistantStore((s) => s.sessionConfig);
  const contextUsage = useAssistantStore((s) => s.contextUsage);
  const switchingConfig = useAssistantStore((s) => s.switchingConfig);
  const connectionMissing = Boolean(sessionConfig?.connection_missing);
  const accountChanged = Boolean(sessionConfig?.account_changed);
  const switchBlocked = disabled || running || hasQueuedMessages;
  const switchDisabled = switchBlocked || switchingConfig;
  const attachDisabled = disabled || isReading || images.length >= MAX_ATTACHED_IMAGES;
  const hasContent = text.trim().length > 0 || images.length > 0;
  const tooManyImages = images.length > MAX_ATTACHED_IMAGES;
  const canSend =
    !disabled &&
    !switchingConfig &&
    !connectionMissing &&
    !accountChanged &&
    !isReading &&
    hasContent &&
    !tooManyImages;
  const previewImage = previewIndex === null ? undefined : images[previewIndex];

  const send = useCallback(() => {
    if (!canSend) return;
    invalidatePendingTranscodes();
    closeSlash();
    const submittedText = text;
    const submittedImages = images;
    voidCall(
      onSend(submittedText.trim(), submittedImages.length > 0 ? submittedImages : undefined).then((accepted) => {
        if (!accepted) return;
        // 新会话发出首条后 key 会换成会话 ID，原 key 下的草稿要在这里一并清掉。
        if (draftKey) {
          const store = useAssistantStore.getState();
          store.setComposerDraft(draftKey, withoutSubmittedText(store.composerDrafts[draftKey] ?? "", submittedText));
        }
        setText((current) => withoutSubmittedText(current, submittedText));
        removeImages(submittedImages.map((image) => image.id));
      }),
    );
  }, [canSend, closeSlash, draftKey, images, invalidatePendingTranscodes, onSend, removeImages, text]);

  useImperativeHandle(ref, () => ({ send }), [send]);

  useEffect(() => {
    const inject = (injected: string) => {
      // 预填只补充，不覆盖用户尚未发送的草稿。
      setText((current) =>
        !current.trim() ? injected : current.includes(injected) ? current : `${current.trimEnd()}\n${injected}`,
      );
      closeSlash();
      void Promise.resolve().then(() => {
        useAssistantStore.getState().setInput("");
      });
      requestAnimationFrame(() => textareaRef.current?.focus());
    };
    // 面板关闭时写入的预填要在输入框挂载后接上，否则会滞留并挡住入口的后续预填。
    const pending = useAssistantStore.getState().input;
    if (pending) inject(pending);
    return useAssistantStore.subscribe((state, prev) => {
      if (!state.input || state.input === prev.input) return;
      inject(state.input);
    });
  }, [closeSlash]);

  useEffect(() => {
    const appendAll = (appends: ContentBlock[][]) => {
      for (const content of appends) {
        const appended = turnPlainText({ type: "user", content });
        if (appended) setText((current) => (current.trim() ? `${current.trimEnd()}\n${appended}` : appended));
        appendImages(turnImageAttachments({ type: "user", content }).map(imagePayloadToAttachment));
      }
    };
    appendAll(useAssistantStore.getState().takeComposerAppends());
    return useAssistantStore.subscribe((state, prev) => {
      if (state.composerAppends.length === 0 || state.composerAppends === prev.composerAppends) return;
      void Promise.resolve().then(() => {
        appendAll(useAssistantStore.getState().takeComposerAppends());
        requestAnimationFrame(() => textareaRef.current?.focus());
      });
    });
  }, [appendImages]);

  const selectSlashCommand = useCallback(
    (command: string) => {
      if (slash) {
        setText(`${text.slice(0, slash.pos)}${command} ${text.slice(slash.end)}`);
      }
      closeSlash();
      textareaRef.current?.focus();
    },
    [closeSlash, slash, text],
  );

  const moveSlashActive = (step: number) => {
    const from = Math.max(0, slashSkills.findIndex((skill) => skill.name === slashActive));
    setSlashActive(slashSkills[(from + step + slashSkills.length) % slashSkills.length].name);
  };

  const handleKeyDown = (event: React.KeyboardEvent<HTMLTextAreaElement>) => {
    const composing = event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229 || composingRef.current;
    if (slashOpen && !composing) {
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        moveSlashActive(event.key === "ArrowDown" ? 1 : -1);
        return;
      }
      if (event.key === "Enter" || event.key === "Tab") {
        event.preventDefault();
        const skill = slashSkills.find((item) => item.name === slashActive) ?? slashSkills[0];
        selectSlashCommand(`/${skill.name}`);
        return;
      }
      if (event.key === "Escape") {
        event.preventDefault();
        closeSlash();
        return;
      }
    }
    if (event.key === "Enter" && !event.shiftKey && !composing) {
      event.preventDefault();
      send();
    }
  };

  const handleChange = (event: React.ChangeEvent<HTMLTextAreaElement>) => {
    const value = event.target.value;
    setText(value);
    const token = findSlashToken(value, event.target.selectionStart ?? value.length, useAssistantStore.getState().skills);
    setSlash(token);
    if (!token || token.filter !== slash?.filter) setSlashActive(undefined);
  };

  const handlePaste = (event: React.ClipboardEvent) => {
    if (attachDisabled) return;
    const files = Array.from(event.clipboardData.items)
      .filter((item) => item.type.startsWith("image/"))
      .map((item) => item.getAsFile())
      .filter((file): file is File => file !== null);
    if (files.length === 0) return;
    event.preventDefault();
    addFiles(files);
  };

  const handleDragOver = (event: React.DragEvent) => {
    if (attachDisabled || !Array.from(event.dataTransfer.items).some((item) => item.kind === "file")) return;
    event.preventDefault();
    setIsDragOver(true);
  };

  const handleDrop = (event: React.DragEvent) => {
    event.preventDefault();
    setIsDragOver(false);
    if (attachDisabled) return;
    const files = Array.from(event.dataTransfer.files).filter((file) => file.type.startsWith("image/"));
    if (files.length > 0) addFiles(files);
  };

  const hasAttachments = images.length > 0;
  useEffect(() => {
    if (draftKey) useAssistantStore.getState().setComposerDraft(draftKey, text);
  }, [draftKey, text]);

  return (
    <div hidden={hidden && !hasQueuedMessages} className="flex shrink-0 flex-col gap-2 border-t border-border p-3">
      <QueuedMessageTray
        onWithdraw={onWithdrawQueued}
        onResend={onResendQueued}
        onSendNow={onSendQueuedNow}
        questionPending={Boolean(hidden)}
        editDisabled={sending}
        supportsQueueWithdrawal={supportsQueueWithdrawal}
      />
      <div hidden={hidden}>
        {top}
        {connectionMissing && (
          <div className="mb-2" data-testid="agent-connection-missing-banner">
            <InlineWarning
              message={t("agent_connection_missing_banner")}
              action={
                switchDisabled
                  ? undefined
                  : {
                      label: t("agent_connection_missing_action"),
                      onClick: () => setPickerOpen(true),
                    }
              }
            />
          </div>
        )}
        {accountChanged && !connectionMissing && (
          <div className="mb-2" data-testid="agent-account-changed-banner">
            <InlineWarning message={t("agent_account_changed_banner")} />
          </div>
        )}
        {(attachError || tooManyImages) && (
          <p role="alert" className="mb-2 text-xs text-destructive">
            {tooManyImages ? t("composer_too_many_images_hint", { count: MAX_ATTACHED_IMAGES }) : attachError}
          </p>
        )}
        <div
          className={cn("rounded-lg transition-shadow duration-fast", isDragOver && "ring-2 ring-primary")}
          onDragOver={handleDragOver}
          onDragLeave={() => setIsDragOver(false)}
          onDrop={handleDrop}
        >
          <InputGroup ref={groupRef}>
            {hasAttachments && (
              <InputGroupAddon align="block-start">
                <AttachmentGroup className="w-full">
                  {images.map((image, index) => (
                    <Attachment key={image.id} size="xs">
                      <AttachmentMedia variant="image">
                        <img src={image.dataUrl} alt="" />
                      </AttachmentMedia>
                      <AttachmentContent>
                        <AttachmentTitle>{t("chat_image_attachment", { index: index + 1 })}</AttachmentTitle>
                      </AttachmentContent>
                      <AttachmentTrigger
                        aria-label={t("chat_image_enlarge", { index: index + 1 })}
                        onClick={() => setPreviewIndex(index)}
                      />
                      <AttachmentActions>
                        <AttachmentAction
                          aria-label={t("composer_remove_image", { index: index + 1 })}
                          onClick={() => removeImage(image.id)}
                        >
                          <X aria-hidden />
                        </AttachmentAction>
                      </AttachmentActions>
                    </Attachment>
                  ))}
                </AttachmentGroup>
              </InputGroupAddon>
            )}
            <InputGroupTextarea
              ref={textareaRef}
              role="combobox"
              rows={1}
              value={text}
              onChange={handleChange}
              onKeyDown={handleKeyDown}
              onCompositionStart={() => {
                composingRef.current = true;
              }}
              onCompositionEnd={() => {
                composingRef.current = false;
              }}
              onPaste={handlePaste}
              onBlur={closeSlash}
              placeholder={placeholder}
              aria-label={t("assistant_input")}
              aria-autocomplete="list"
              aria-expanded={slashOpen}
              aria-controls={slashOpen ? slashListId : undefined}
              aria-activedescendant={slashOpen ? slashActiveId : undefined}
              disabled={disabled}
              className="min-h-9"
            />
            <InputGroupAddon align="block-end">
              <InputGroupButton
                size="icon-sm"
                className="shrink-0"
                onClick={() => fileInputRef.current?.click()}
                disabled={attachDisabled}
                aria-label={
                  images.length >= MAX_ATTACHED_IMAGES
                    ? t("max_images_hint", { count: MAX_ATTACHED_IMAGES })
                    : t("attach_image")
                }
              >
                <Paperclip aria-hidden />
              </InputGroupButton>
              <AgentSessionConfigBar
                sessionConfig={sessionConfig}
                hasExistingSession={currentSessionId !== null}
                disabled={switchBlocked}
                switching={switchingConfig}
                pickerOpen={pickerOpen}
                onPickerOpenChange={setPickerOpen}
                onSwitchConfig={onSwitchConfig}
              />
              <ContextUsageIndicator contextUsage={contextUsage} />
              {sending ? (
                <Button size="icon-sm" className="ml-auto shrink-0" disabled aria-label={t("send_message_pending")}>
                  <Loader2 aria-hidden className="animate-spin" />
                </Button>
              ) : running && !hasContent && supportsInterrupt ? (
                <Button variant="outline" size="icon-sm" className="ml-auto shrink-0" onClick={onInterrupt} aria-label={t("stop_session")}>
                  <Square aria-hidden />
                </Button>
              ) : (
                <Button size="icon-sm" className="ml-auto shrink-0" onClick={send} disabled={!canSend} aria-label={t("send_message")}>
                  <ArrowUp aria-hidden />
                </Button>
              )}
            </InputGroupAddon>
          </InputGroup>
        </div>

        <input
          ref={fileInputRef}
          type="file"
          multiple
          accept="image/*"
          aria-label={t("upload_attachment_aria")}
          className="hidden"
          onChange={(event) => {
            const files = Array.from(event.target.files ?? []);
            if (files.length > 0) addFiles(files);
            event.target.value = "";
          }}
        />

        <SlashCommandMenu
          anchor={groupRef}
          skills={slashSkills}
          active={slashActive}
          onActiveChange={setSlashActive}
          onSelect={selectSlashCommand}
          onClose={closeSlash}
          onIdsChange={handleSlashIds}
        />
      </div>

      <Dialog open={previewImage !== undefined} onOpenChange={(open) => !open && setPreviewIndex(null)}>
        <DialogContent size="xl">
          <DialogHeader>
            <DialogTitle>{t("chat_image_attachment", { index: (previewIndex ?? 0) + 1 })}</DialogTitle>
          </DialogHeader>
          <DialogBody tabIndex={0} role="region" aria-label={t("chat_image_attachment", { index: (previewIndex ?? 0) + 1 })}>
            {previewImage && <img src={previewImage.dataUrl} alt="" className="mx-auto block h-auto max-w-full rounded-md" />}
          </DialogBody>
        </DialogContent>
      </Dialog>
    </div>
  );
}
