import { lazy, Suspense, useCallback, useContext, useEffect, useImperativeHandle, useRef, useState, type Ref } from "react";
import { ArrowUp, Loader2, AtSign, Paperclip, Plus, Square, X } from "lucide-react";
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
  type ComposerAttachment,
} from "@/hooks/useImageAttachments";
import { CHAT_FILE_TYPES, isChatFile, useChatAttachments } from "@/hooks/useChatAttachments";
import { ChatMedia } from "./ChatMedia";
import { draftRefKey, type DraftRef, hasActiveQueuedMessages, useAssistantStore } from "@/stores/assistant-store";
import type { AgentSessionConfigPatch, SkillInfo } from "@/types";
import { voidCall } from "@/utils/async";
import { AgentPickerSkeleton } from "../shared/StudioSkeleton";
import { DropdownMenu, DropdownMenuTrigger, DropdownMenuContent, DropdownMenuItem } from "@/components/ui/dropdown-menu";
import type { AssistantSessionApi } from "@/hooks/useAssistantSession";
import { Popover, PopoverContent } from "@/components/ui/popover";
import { useMentions } from "./useMentions";
import { AgentQueuedTray } from "./AgentQueuedTray";
import { StudioContext } from "../studio-context";
import {
  MANAGE_SKILLS, isCommittedSlashCommand, slashKeyOf, slashTriggerOf, SlashCommandMenu, useSlashCommands,
} from "./SlashCommandMenu";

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
  onSend: (text: string, files?: ComposerAttachment[]) => Promise<boolean>;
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
  const focusSeq = useAssistantStore((s) => (s.composerFocus?.key === draftKey ? s.composerFocus.seq : 0));
  const text = feedbackId ? feedback.text : draftText;
  const setText = useCallback((value: string) => useAssistantStore.getState().setComposerDraft(draftKey, value), [draftKey]);
  const [isDragOver, setIsDragOver] = useState(false);
  const [previewIndex, setPreviewIndex] = useState<number | null>(null);
  const [pickerOpen, setPickerOpen] = useState(false);

  const mention = useMentions(draftKey, currentRef);
  const [slash, setSlash] = useState<SlashToken | null>(null);
  const [slashActive, setSlashActive] = useState<string | undefined>();
  const [slashListId, setSlashListId] = useState<string | undefined>();
  const [slashActiveId, setSlashActiveId] = useState<string | undefined>();
  const studio = useContext(StudioContext);
  const closeSlash = useCallback(() => {
    setSlash(null);
    setSlashActive(undefined);
  }, []);
  const handleSlashIds = useCallback((listId: string | undefined, activeId: string | undefined) => {
    setSlashListId(listId);
    setSlashActiveId(activeId);
  }, []);

  const {
    images, media, uploads, count, removeMedia,
    error: attachError,
    isReading,
    addFiles,
    removeImage,
    removeImages, clearMedia,
    invalidatePendingTranscodes,
  } = useChatAttachments();
  // 换会话时就地换成该会话的草稿，不重挂输入框（附件区、斜杠菜单等状态跟着组件走）。
  // 附件属于原会话：已完成的移除，转码中的作废，免得解码完成后落进新会话。
  const input = useAssistantStore((s) => s.input);
  const [shownDraftKey, setShownDraftKey] = useState(draftKey);
  if (feedbackId || questionPending || input || draftKey !== shownDraftKey) {
    if (mention.token) mention.setToken(null);
    if (slash) closeSlash();
  }
  if (draftKey !== shownDraftKey) {
    setShownDraftKey(draftKey);
    clearMedia();
    if (images.length > 0) removeImages(images.map((image) => image.id));
    invalidatePendingTranscodes();
  }
  const hasQueuedMessages = useAssistantStore(hasActiveQueuedMessages);
  const currentSessionId = useAssistantStore((s) => s.currentSessionId);
  const slashSkills = useSlashCommands(slash?.filter ?? null, {
    atStart: text.slice(0, slash?.pos).trim() === "",
    hasAttachments: count > 0 || !!mention.references?.length,
    hasSession: Boolean(currentSessionId),
  });
  const slashOpen = slashSkills.length > 0;
  const sessionConfig = useAssistantStore((s) => s.sessionConfig);

  const switchingConfig = useAssistantStore((s) => s.switchingConfig);
  const connectionMissing = Boolean(sessionConfig?.connection_missing);
  const accountChanged = Boolean(sessionConfig?.account_changed);
  const switchBlocked = disabled || running || hasQueuedMessages;
  const switchDisabled = switchBlocked || switchingConfig;
  const attachDisabled = !!feedbackId || disabled || isReading || count >= MAX_ATTACHED_IMAGES;
  const hasContent = text.trim().length > 0 || (!feedbackId && count > 0);
  const tooManyImages = images.length > MAX_ATTACHED_IMAGES;
  const canSend = !disabled && hasContent && (feedbackId
    ? !!onFeedback
    : !switchingConfig && !connectionMissing && !isReading && !tooManyImages);
  const previewImage = previewIndex === null ? undefined : images[previewIndex];

  const selectReference = (ref: DraftRef) => {
    if (textareaRef.current) mention.select(ref, textareaRef.current);
  };
  const closeMenus = () => {
    closeSlash();
    mention.setToken(null);
  };
  const openReferences = () => {
    const input = textareaRef.current;
    if (!input) return;
    const pos = input.selectionEnd;
    const prefix = text.slice(0, pos);
    const after = text.slice(pos);
    const insertion = prefix && !/\s$/.test(prefix) ? " @" : "@";
    const trailing = after && !/^\s/.test(after) ? " " : "";
    const cursor = prefix.length + insertion.length;
    const value = prefix + insertion + trailing + after;
    setText(value);
    mention.update(value, cursor);
    requestAnimationFrame(() => {
      input.focus();
      input.setSelectionRange(cursor, cursor);
    });
  };

  const send = useCallback(() => {
    if (!canSend) return;
    if (feedbackId) {
      onFeedback?.(feedbackId, text.trim());
      return;
    }
    invalidatePendingTranscodes();
    closeSlash();
    voidCall(
      onSend(text.trim(), count ? [...images, ...media.map(({ attachment_id }) => ({ attachment_id }))] : undefined).then((accepted) => {
        if (!accepted) return;
        removeImages(images.map((image) => image.id));
        media.forEach(item => removeMedia(item.attachment_id));
      }),
    );
  }, [canSend, closeSlash, count, media, removeMedia, feedbackId, onFeedback, images, invalidatePendingTranscodes, onSend, removeImages, text]);

  useImperativeHandle(ref, () => ({ send }), [send]);

  const focusedSeq = useRef(0);
  useEffect(() => {
    if (!focusSeq || focusSeq === focusedSeq.current || disabled || feedbackId || questionPending) return;
    const frame = requestAnimationFrame(() => {
      const node = textareaRef.current;
      if (!node || useAssistantStore.getState().composerFocus?.key !== draftKey) return;
      node.focus();
      node.setSelectionRange(node.value.length, node.value.length);
      focusedSeq.current = focusSeq;
    });
    return () => cancelAnimationFrame(frame);
  }, [disabled, draftKey, feedbackId, focusSeq, questionPending]);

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

  const manageSkills = () => {
    closeSlash();
    if (studio) studio.go({ ...studio.location, view: "settings", settingsTab: "skills" });
  };

  const moveSlashActive = (step: number) => {
    const names = [...slashSkills.map(slashKeyOf), MANAGE_SKILLS];
    const from = Math.max(0, names.indexOf(slashActive ?? ""));
    setSlashActive(names[(from + step + names.length) % names.length]);
  };

  const handleKeyDown = (event: React.KeyboardEvent<HTMLTextAreaElement>) => {
    const composing = event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229 || composingRef.current;
    if (mention.token && !composing) {
      const { matches, active } = mention;
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        mention.setToken(null);
        return;
      }
      if (matches.length && (event.key === "ArrowDown" || event.key === "ArrowUp")) {
        event.preventDefault();
        const step = event.key === "ArrowDown" ? 1 : -1;
        mention.setIndex((matches.indexOf(active) + step + matches.length) % matches.length);
        return;
      }
      if (active && !event.shiftKey && (event.key === "Enter" || event.key === "Tab")) {
        event.preventDefault();
        selectReference(active.ref);
        return;
      }
    }
    if (slashOpen && !composing) {
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        moveSlashActive(event.key === "ArrowDown" ? 1 : -1);
        return;
      }
      if (event.key === "Enter" || event.key === "Tab") {
        event.preventDefault();
        if (slashActive === MANAGE_SKILLS) return manageSkills();
        const skill = slashSkills.find((item) => slashKeyOf(item) === slashActive) ?? slashSkills[0];
        selectSlashCommand(slashTriggerOf(skill));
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
    const cursor = event.target.selectionStart;
    const token = mention.update(value, cursor) ? null : findSlashToken(value, cursor, useAssistantStore.getState().skills);
    setSlash(token);
    if (!token || token.filter !== slash?.filter) setSlashActive(undefined);
  };

  const handlePaste = (event: React.ClipboardEvent) => {
    if (attachDisabled) return;
    const files = Array.from(event.clipboardData.items)
      .filter((item) => isChatFile(item))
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
    const files = Array.from(event.dataTransfer.files).filter(isChatFile);
    if (files.length > 0) addFiles(files);
  };

  const hasAttachments = !feedbackId && images.length > 0;
  const showStop = running && supportsInterrupt;

  return (
    <div className="flex min-w-0 shrink-0 flex-col gap-2 px-[12px] pt-1 pb-3 max-md:px-2">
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
            {!feedbackId && !!mention.references?.length && (
              <InputGroupAddon align="block-start" className="flex-wrap">
                {mention.references.map(ref => (
                  <span key={draftRefKey(ref)} data-testid="studio-agent-draft-ref" className="inline-flex h-6 min-w-0 max-w-full items-center gap-1 rounded-md bg-muted px-1 text-xs text-foreground">
                    <AtSign aria-hidden className="size-3 shrink-0 text-muted-foreground" />
                    <span className="truncate">{mention.label(ref)}</span>
                    <button type="button" aria-label={t("studio_agent_ref_remove", { ref: mention.label(ref) })}
                      onClick={() => useAssistantStore.getState().removeComposerReference(draftKey, ref)}
                      className="grid size-5 shrink-0 place-items-center rounded-sm hover:bg-background focus-visible:ring-2 focus-visible:ring-ring">
                      <X aria-hidden className="size-3" />
                    </button>
                  </span>
                ))}
              </InputGroupAddon>
            )}
            {!feedbackId && (media.length > 0 || uploads.length > 0) && (
              <div className="w-full px-2 pt-2">
                <ChatMedia media={media} uploads={uploads} onRemove={removeMedia} />
              </div>
            )}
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
              onBlur={closeMenus}
              onSelect={event => {
                if (mention.token && event.currentTarget.selectionStart !== mention.token.cursor) mention.setToken(null);
              }}
              placeholder={placeholder}
              aria-label={t("assistant_input")}
              aria-autocomplete="list"
              onFocus={() => useAssistantStore.getState().refreshSkills({ onFocus: true })}
              aria-expanded={slashOpen || !!mention.token}
              aria-controls={mention.token ? mention.listId : slashOpen ? slashListId : undefined}
              aria-activedescendant={mention.active ? mention.listId + "-active" : slashOpen ? slashActiveId : undefined}
              disabled={disabled && !questionPending}
              readOnly={questionPending}
              className="min-h-14 max-h-[25vh] text-sm leading-relaxed"
            />
            <InputGroupAddon align="block-end" className="max-md:min-w-0 max-md:flex-wrap max-md:gap-1 max-md:px-1.5 max-md:[&>button]:size-10">
              <DropdownMenu>
                <DropdownMenuTrigger render={<InputGroupButton size="icon-sm" disabled={disabled || !!feedbackId} aria-label={t("agent_add_context")} />}>
                  <Plus aria-hidden />
                </DropdownMenuTrigger>
                <DropdownMenuContent side="top" align="start">
                  <DropdownMenuItem disabled={attachDisabled} onClick={() => fileInputRef.current?.click()}>
                    <Paperclip aria-hidden />{count >= MAX_ATTACHED_IMAGES ? t("max_attachments_hint", { count: MAX_ATTACHED_IMAGES }) : t("attach_image")}
                  </DropdownMenuItem>
                  <DropdownMenuItem onClick={openReferences}>
                    <AtSign aria-hidden />{t("studio_agent_ref_add")}
                  </DropdownMenuItem>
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
          accept={CHAT_FILE_TYPES}
          aria-label={t("upload_attachment_aria")}
          className="hidden"
          onChange={(event) => {
            const files = Array.from(event.target.files ?? []);
            if (files.length > 0) addFiles(files);
            event.target.value = "";
          }}
        />

        <Popover open={!!mention.token} onOpenChange={open => { if (!open) mention.setToken(null); }}>
          <PopoverContent anchor={groupRef} side="top" align="start" sideOffset={6} initialFocus={false} finalFocus={false}
            className="w-(--anchor-width) p-1">
            <div role="listbox" id={mention.listId} aria-label={t("studio_agent_ref_add")} className="max-h-64 overflow-y-auto overscroll-contain">
              {!!mention.token && !mention.matches.length && <p className="p-2 text-xs text-muted-foreground">{t("studio_agent_ref_no_match")}</p>}
              {mention.matches.map((item, index) => {
                const { ref, detail } = item;
                const active = item === mention.active;
                return (
                  <button type="button" tabIndex={-1} key={draftRefKey(ref)} role="option" aria-selected={active}
                    id={active ? mention.listId + "-active" : undefined}
                    ref={active ? node => node?.scrollIntoView?.({ block: "nearest" }) : undefined}
                    onMouseDown={event => event.preventDefault()} onMouseMove={() => mention.setIndex(index)}
                    onClick={() => selectReference(ref)}
                    className={cn("flex w-full cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-sm", active && "bg-muted")}>
                    <span className="truncate">{mention.label(ref)}</span>
                    {detail && <span className="min-w-0 flex-1 truncate text-xs text-muted-foreground">{detail}</span>}
                    {currentRef && draftRefKey(currentRef) === draftRefKey(ref) &&
                      <span className="ml-auto shrink-0 text-xs text-primary">{t("studio_agent_ref_current")}</span>}
                  </button>
                );
              })}
            </div>
          </PopoverContent>
        </Popover>
        <SlashCommandMenu
          anchor={groupRef}
          skills={slashSkills}
          searching={!!slash?.filter.trim()}
          onManage={manageSkills}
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
