import { lazy, Suspense, useCallback, useEffect, useImperativeHandle, useRef, useState, type Ref } from "react";
import { ArrowLeftRight, ArrowUp, Loader2, AtSign, Paperclip, Plus, Square, X } from "lucide-react";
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
  MAX_ATTACHED_IMAGES,
  useImageAttachments,
  type AttachedImage,
} from "@/hooks/useImageAttachments";
import { type DraftRef, hasActiveQueuedMessages, useAssistantStore } from "@/stores/assistant-store";
import type { AgentSessionConfigPatch, SkillInfo } from "@/types";
import { voidCall } from "@/utils/async";
import { AgentPickerSkeleton } from "../shared/StudioSkeleton";
import { DropdownMenu, DropdownMenuTrigger, DropdownMenuContent, DropdownMenuItem } from "@/components/ui/dropdown-menu";
import type { AssistantSessionApi } from "@/hooks/useAssistantSession";
import { AgentQueuedTray } from "./AgentQueuedTray";
import { isCommittedSlashCommand, SlashCommandMenu, useSlashCommands } from "./SlashCommandMenu";

const AgentModelPicker = lazy(() => import("./AgentModelPicker"));

export interface AgentComposerHandle {
  send: () => void;
}

interface AgentComposerProps {
  ref?: Ref<AgentComposerHandle>;
  disabled: boolean;
  running: boolean;
  sending: boolean;
  supportsInterrupt?: boolean;
  supportsSteer?: boolean;
  placeholder: string;
  questionPending?: boolean;
  feedbackId?: string;
  onFeedback?: (id: string, text: string) => void;
  onSend: (text: string, images?: AttachedImage[], episodeId?: number) => Promise<boolean>;
  onInterrupt: () => void;
  onQueueAction: AssistantSessionApi["updateQueuedMessage"];
  onSwitchConfig: (patch: AgentSessionConfigPatch) => Promise<boolean>;
  currentRef: DraftRef | null;
  /** 草稿归属（项目 + 会话）；换 key 时就地载入该会话的草稿。 */
  draftKey: string;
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

export function AgentComposer({
  ref,
  disabled,
  running,
  sending,
  supportsInterrupt = true,
  supportsSteer = false,
  placeholder,
  questionPending = false,
  feedbackId,
  onFeedback,
  onSend,
  onInterrupt,
  onQueueAction,
  onSwitchConfig,
  currentRef,
  draftKey,
}: AgentComposerProps) {
  const { t } = useTranslation("dashboard");
  const groupRef = useRef<HTMLDivElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const composingRef = useRef(false);
  // 审批只接收纯文本。原会话草稿、引用和附件保留到审批结束。
  const [feedback, setFeedback] = useState({ id: feedbackId, text: "" });
  if (feedback.id !== feedbackId) setFeedback({ id: feedbackId, text: "" });
  const draftText = useAssistantStore((s) => s.composerDrafts[draftKey]?.text ?? "");
  const text = feedbackId ? feedback.text : draftText;
  const setText = useCallback((value: string) => useAssistantStore.getState().setComposerDraft(draftKey, value), [draftKey]);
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
    removeImage,
    removeImages,
    invalidatePendingTranscodes,
  } = useImageAttachments();
  // 换会话时就地换成该会话的草稿，不重挂输入框（附件区、斜杠菜单等状态跟着组件走）。
  // 附件属于原会话：已完成的移除，转码中的作废，免得解码完成后落进新会话。
  const input = useAssistantStore((s) => s.input);
  const [shownDraftKey, setShownDraftKey] = useState(draftKey);
  if (slash && (feedbackId || questionPending || input || draftKey !== shownDraftKey)) closeSlash();
  if (draftKey !== shownDraftKey) {
    setShownDraftKey(draftKey);
    if (images.length > 0) removeImages(images.map((image) => image.id));
    invalidatePendingTranscodes();
  }
  const hasQueuedMessages = useAssistantStore(hasActiveQueuedMessages);
  const currentSessionId = useAssistantStore((s) => s.currentSessionId);
  const sessionConfig = useAssistantStore((s) => s.sessionConfig);

  const switchingConfig = useAssistantStore((s) => s.switchingConfig);
  const connectionMissing = Boolean(sessionConfig?.connection_missing);
  const accountChanged = Boolean(sessionConfig?.account_changed);
  const switchBlocked = disabled || running || hasQueuedMessages;
  const switchDisabled = switchBlocked || switchingConfig;
  const attachDisabled = !!feedbackId || disabled || isReading || images.length >= MAX_ATTACHED_IMAGES;
  const hasContent = text.trim().length > 0 || (!feedbackId && images.length > 0);
  const tooManyImages = images.length > MAX_ATTACHED_IMAGES;
  const canSend = !disabled && hasContent && (feedbackId
    ? !!onFeedback
    : !switchingConfig && !connectionMissing && !accountChanged && !isReading && !tooManyImages);
  const previewImage = previewIndex === null ? undefined : images[previewIndex];

  const frozenRef = useAssistantStore((s) => s.composerDrafts[draftKey]?.reference);
  const setReference = useAssistantStore((s) => s.setComposerReference);
  useEffect(() => {
    if (draftText.trim() && frozenRef === undefined) setReference(draftKey, currentRef);
  }, [currentRef, draftKey, frozenRef, draftText, setReference]);
  const draftRef = frozenRef === "dismissed" ? null : frozenRef === undefined ? currentRef : frozenRef;
  const stale = frozenRef !== "dismissed" && frozenRef !== undefined && currentRef !== null && JSON.stringify(frozenRef) !== JSON.stringify(currentRef);

  const refLabel = useCallback(
    (ref: DraftRef) => {
      if (ref.kind === "shot") return t("studio_agent_ref_shot", { episode: ref.episode_id, id: ref.shot_id });
      if (ref.kind === "asset") return t("studio_agent_ref_asset", { type: t(`studio_agent_ref_type_${ref.asset_type}`), id: ref.asset_id });
      return t("studio_episode_number", { episode: ref.episode_id });
    },
    [t],
  );
  const prepareMessage = useCallback(
    // 引用附在正文之后：会话标题取自首条消息开头，不能被引用占满。
    (text: string) => ({
      content: draftRef ? `${text}\n\n${t("studio_agent_ref_note", { ref: refLabel(draftRef) })}` : text,
      episodeId: draftRef && draftRef.kind !== "asset" ? draftRef.episode_id : undefined,
    }),
    [draftRef, refLabel, t],
  );

  const referenceChip = !feedbackId && (draftRef || stale) ? (
    <div data-testid="studio-agent-draft-ref" className="inline-flex h-6 min-w-0 max-w-full items-center gap-1 rounded-md bg-muted px-1 text-xs text-foreground">
      {draftRef && <>
        <AtSign aria-hidden className="size-3 shrink-0 text-muted-foreground" />
        <span className="min-w-0 truncate">{refLabel(draftRef)}</span>
      </>}
      {stale && currentRef && (
        <button type="button" onClick={() => setReference(draftKey, currentRef)}
          aria-label={t("studio_agent_ref_rebind", { ref: refLabel(currentRef) })}
          className="inline-flex min-w-0 items-center gap-1 rounded-sm text-primary hover:underline focus-visible:ring-2 focus-visible:ring-ring">
          <ArrowLeftRight aria-hidden className="size-3 shrink-0" />
          <span className="truncate">{refLabel(currentRef)}</span>
        </button>
      )}
      {draftRef && <button type="button" aria-label={t("studio_agent_ref_remove", { ref: refLabel(draftRef) })}
        onClick={() => setReference(draftKey, "dismissed")}
        className="grid size-5 shrink-0 place-items-center rounded-sm text-muted-foreground hover:bg-background focus-visible:ring-2 focus-visible:ring-ring">
        <X aria-hidden className="size-3" />
      </button>}
    </div>
  ) : null;

  const send = useCallback(() => {
    if (!canSend) return;
    if (feedbackId) {
      onFeedback?.(feedbackId, text.trim());
      return;
    }
    invalidatePendingTranscodes();
    closeSlash();
    const { content, episodeId } = prepareMessage(text.trim());
    voidCall(
      onSend(content, images.length > 0 ? images : undefined, episodeId).then((accepted) => {
        if (accepted) removeImages(images.map((image) => image.id));
      }),
    );
  }, [canSend, closeSlash, feedbackId, onFeedback, images, invalidatePendingTranscodes, onSend, prepareMessage, removeImages, text]);

  useImperativeHandle(ref, () => ({ send }), [send]);

  // 挂载前和发送期间的预填都追加到所属草稿，保留尚未发送的内容。
  useEffect(() => {
    const store = useAssistantStore.getState();
    if (!input || store.input !== input) return;
    const current = store.composerDrafts[draftKey]?.text ?? "";
    if (!current.trim()) setText(input);
    else if (!current.includes(input)) setText(`${current.trimEnd()}\n${input}`);
    store.setInput("");
    requestAnimationFrame(() => textareaRef.current?.focus());
  }, [draftKey, input, setText]);

  const selectSlashCommand = useCallback(
    (command: string) => {
      if (slash) {
        setText(`${text.slice(0, slash.pos)}${command} ${text.slice(slash.end)}`);
      }
      closeSlash();
      textareaRef.current?.focus();
    },
    [closeSlash, setText, slash, text],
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
    if (feedbackId) return setFeedback({ id: feedbackId, text: value });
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

  const hasAttachments = !feedbackId && images.length > 0;
  const showStop = running && supportsInterrupt;

  return (
    <div className="flex shrink-0 flex-col gap-2 px-[12px] pt-1 pb-3">
      <AgentQueuedTray
        onQueueAction={onQueueAction}
        questionPending={questionPending || !!feedbackId}
        running={running}
        supportsSteer={supportsSteer}
      />
      <div>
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
        {!feedbackId && (attachError || tooManyImages) && (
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
          <InputGroup ref={groupRef} className="glass-surface rounded-2xl shadow-md">
            {referenceChip && <InputGroupAddon align="block-start">{referenceChip}</InputGroupAddon>}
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
              data-agent-composer=""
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
              disabled={disabled && !questionPending}
              readOnly={questionPending}
              className="min-h-14 max-h-[25vh] text-sm leading-relaxed"
            />
            <InputGroupAddon align="block-end">
              <DropdownMenu>
                <DropdownMenuTrigger render={<InputGroupButton size="icon-sm" disabled={disabled || !!feedbackId} aria-label={t("agent_add_context")} />}>
                  <Plus aria-hidden />
                </DropdownMenuTrigger>
                <DropdownMenuContent side="top" align="start">
                  <DropdownMenuItem disabled={attachDisabled} onClick={() => fileInputRef.current?.click()}>
                    <Paperclip aria-hidden />{images.length >= MAX_ATTACHED_IMAGES ? t("max_images_hint", { count: MAX_ATTACHED_IMAGES }) : t("attach_image")}
                  </DropdownMenuItem>
                  {currentRef && <DropdownMenuItem onClick={() => setReference(draftKey, currentRef)}>
                    <AtSign aria-hidden />{refLabel(currentRef)}
                  </DropdownMenuItem>}
                </DropdownMenuContent>
              </DropdownMenu>
              <Suspense fallback={<AgentPickerSkeleton />}>
                <AgentModelPicker
                  anchor={groupRef}
                  sessionConfig={sessionConfig}
                  hasExistingSession={currentSessionId !== null}
                  disabled={switchBlocked}
                  switching={switchingConfig}
                  pickerOpen={pickerOpen}
                  onPickerOpenChange={setPickerOpen}
                  onSwitchConfig={onSwitchConfig}
                />
              </Suspense>
              {showStop && (
                <Button variant="outline" size="icon-sm" className="shrink-0" onClick={onInterrupt} aria-label={t("stop_session")}>
                  <Square aria-hidden />
                </Button>
              )}
              {(!showStop || hasContent) && (
                <Button size="icon-sm" className="shrink-0" onClick={send} disabled={!canSend}
                  aria-label={t(sending ? "send_message_pending" : feedbackId ? "agent_approval_deny_with_feedback" : "send_message")}>
                  {sending ? <Loader2 aria-hidden className="animate-spin" /> : <ArrowUp aria-hidden />}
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
