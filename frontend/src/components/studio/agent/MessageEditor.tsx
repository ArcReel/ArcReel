import { useCallback, useEffect, useRef, useState } from "react";
import { Paperclip, TriangleAlert, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { ImagePayload, MediaAttachment, MessageAttachment } from "@/types";
import { Bubble, BubbleContent } from "@/components/ui/bubble";
import { Button } from "@/components/ui/button";
import { Message, MessageContent } from "@/components/ui/message";
import { Textarea } from "@/components/ui/textarea";
import {
  attachmentToImagePayload,
  imagePayloadToAttachment,
  MAX_ATTACHED_IMAGES,
} from "@/hooks/useImageAttachments";
import { CHAT_FILE_TYPES, isChatFile, useChatAttachments } from "@/hooks/useChatAttachments";
import { ChatMedia } from "./ChatMedia";


interface MessageEditorProps {
  queued?: boolean;
  initialText: string;
  initialImages: ImagePayload[];
  initialMedia: MediaAttachment[];
  submitting: boolean;
  canSubmit: boolean;
  onCancel: () => void;
  onSubmit: (text: string, files: MessageAttachment[]) => void;
}

export function MessageEditor({
  queued = false,
  initialText,
  initialImages, initialMedia,
  submitting,
  canSubmit,
  onCancel,
  onSubmit,
}: MessageEditorProps) {
  const { t } = useTranslation("dashboard");
  const [text, setText] = useState(initialText);
  const {
    images, media, uploads, count, removeMedia,
    error: attachError,
    isReading,
    addFiles,
    removeImage,
    invalidatePendingTranscodes,
  } = useChatAttachments(() => initialImages.map(imagePayloadToAttachment), initialMedia);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const isComposingRef = useRef(false);

  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.focus();
    el.setSelectionRange(el.value.length, el.value.length);
  }, []);

  const hasContent = Boolean(text.trim()) || count > 0;
  const attachDisabled = submitting || isReading || count >= MAX_ATTACHED_IMAGES;

  const submit = useCallback(() => {
    if (submitting || !canSubmit || !hasContent || isReading) return;
    invalidatePendingTranscodes();
    onSubmit(text, [...images.map(attachmentToImagePayload), ...media.map(({ attachment_id }) => ({ attachment_id }))]);
  }, [text, images, media, hasContent, isReading, submitting, canSubmit, onSubmit, invalidatePendingTranscodes]);

  const handlePaste = useCallback((event: React.ClipboardEvent<HTMLTextAreaElement>) => {
    if (attachDisabled) return;
    const files = Array.from(event.clipboardData.items)
      .filter((item) => isChatFile(item))
      .map((item) => item.getAsFile())
      .filter((file): file is File => file !== null);
    if (files.length === 0) return;
    event.preventDefault();
    addFiles(files);
  }, [addFiles, attachDisabled]);

  return (
    <Message align="end">
      <MessageContent>
        <Bubble variant="tinted" align="end" className="w-full max-w-[85%]">
          <BubbleContent className="w-full">
            <div className="flex flex-col gap-2"
              onDragOver={event => {
                if (Array.from(event.dataTransfer?.types ?? []).includes("Files")) event.preventDefault();
              }}
              onDrop={event => {
                if (!Array.from(event.dataTransfer?.types ?? []).includes("Files")) return;
                event.preventDefault();
                if (!attachDisabled) addFiles(Array.from(event.dataTransfer.files));
              }}>
              <ChatMedia media={media} uploads={uploads} onRemove={submitting ? undefined : removeMedia} />
              {images.length > 0 && (
                <div className="flex flex-wrap gap-2 pt-1.5 pr-1.5">
                  {images.map(({ id, dataUrl }, index) => (
                    <div key={id} className="relative">
                      <img
                        src={dataUrl}
                        alt={t("message_edit_attachment", { index: index + 1, total: images.length })}
                        className="size-14 rounded-md border border-border object-cover"
                      />
                      <Button
                        variant="secondary"
                        size="icon-xs"
                        className="absolute -top-1.5 -right-1.5"
                        disabled={submitting}
                        onClick={() => removeImage(id)}
                        aria-label={t("message_edit_remove_attachment", { index: index + 1, total: images.length })}
                      >
                        <X aria-hidden />
                      </Button>
                    </div>
                  ))}
                </div>
              )}
              <div className="flex flex-wrap items-center gap-2">
                <Button
                  variant="outline"
                  size="xs"
                  disabled={attachDisabled}
                  onClick={() => fileInputRef.current?.click()}
                >
                  <Paperclip data-icon="inline-start" aria-hidden />
                  {count >= MAX_ATTACHED_IMAGES
                    ? t("max_attachments_hint", { count: MAX_ATTACHED_IMAGES })
                    : t("attach_image")}
                </Button>
                {attachError && <span role="alert" className="text-xs text-destructive">{attachError}</span>}
                <input
                  ref={fileInputRef}
                  type="file"
                  multiple
                  accept={CHAT_FILE_TYPES}
                  aria-label={t("upload_attachment_aria")}
                  className="hidden"
                  disabled={submitting}
                  onChange={(event) => {
                    addFiles(Array.from(event.target.files ?? []));
                    event.target.value = "";
                  }}
                />
              </div>
              <Textarea
                ref={textareaRef}
                value={text}
                rows={2}
                disabled={submitting}
                aria-label={t("message_edit_textarea_label")}
                onChange={(event) => setText(event.target.value)}
                onPaste={handlePaste}
                onCompositionStart={() => {
                  isComposingRef.current = true;
                }}
                onCompositionEnd={() => {
                  isComposingRef.current = false;
                }}
                onKeyDown={(event) => {
                  if (event.key === "Escape") {
                    if (submitting) return;
                    event.preventDefault();
                    onCancel();
                  } else if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
                    const native = event.nativeEvent;
                    if (native.isComposing || native.keyCode === 229 || isComposingRef.current) return;
                    event.preventDefault();
                    submit();
                  }
                }}
              />
              {!queued && <p className="flex items-start gap-1.5 text-xs text-warn">
                <TriangleAlert aria-hidden className="mt-0.5 size-3 shrink-0" />
                {t("message_edit_consequence")}
              </p>}
              <div className="flex items-center justify-end gap-2">
                <span className="mr-auto text-xs text-subtle-foreground">{t("message_edit_resend_hint")}</span>
                <Button variant="outline" size="xs" disabled={submitting} onClick={onCancel}>
                  {t("message_edit_cancel")}
                </Button>
                <Button size="xs" disabled={submitting || !canSubmit || !hasContent || isReading} onClick={submit}>
                  {queued ? t("queued_message_save") : submitting ? t("message_edit_resending") : t("message_edit_resend")}
                </Button>
              </div>
            </div>
          </BubbleContent>
        </Bubble>
      </MessageContent>
    </Message>
  );
}
