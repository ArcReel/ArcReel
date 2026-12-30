import { useEffect, useState } from "react";
import { FileAudio, FileVideo, Loader2, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { formatFileSize } from "@/utils/file-size";
import { agentApi } from "@/api/agent";
import type { MediaAttachment } from "@/types";
import type { MediaUpload } from "@/hooks/useChatAttachments";

function Preview({ item }: { item: MediaAttachment }) {
  const { t } = useTranslation("dashboard");
  const [open, setOpen] = useState(false);
  const [src, setSrc] = useState<string>();
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    let url: string | undefined;
    void agentApi.previewAssistantMedia(item.url, controller.signal).then(blob => {
      if (controller.signal.aborted) return;
      url = URL.createObjectURL(blob);
      setSrc(url);
    }).catch(() => { if (!controller.signal.aborted) setFailed(true); });
    return () => {
      controller.abort();
      if (url) URL.revokeObjectURL(url);
    };
  }, [item.url, open]);
  const Icon = item.kind === "audio" ? FileAudio : FileVideo;
  const Player = item.kind;
  return (
    <div className="min-w-0 flex-1">
      <button type="button" aria-expanded={open} aria-label={t("chat_media_preview", { name: item.name })}
        className="flex w-full min-w-0 items-center gap-1.5 text-xs hover:text-primary"
        onClick={() => { setSrc(undefined); setFailed(false); setOpen(!open); }}>
        {open && !src && !failed ? <Loader2 className="size-4 shrink-0 animate-spin" aria-hidden /> : <Icon className="size-4 shrink-0" aria-hidden />}
        <span className="truncate">{item.name}</span>
        <span className="ml-auto shrink-0 text-muted-foreground">{formatFileSize(item.size_bytes)}</span>
      </button>
      {open && failed && <span role="alert" className="text-xs text-destructive">{t("chat_preview_failed")}</span>}
      {open && src && <Player controls src={src} aria-label={item.name} onError={() => setFailed(true)}
        className="mt-2 max-h-40 w-full rounded-md" />}
    </div>
  );
}

export function ChatMedia({ media, uploads = [], onRemove }: {
  media: MediaAttachment[];
  uploads?: MediaUpload[];
  onRemove?: (id: string) => void;
}) {
  const { t } = useTranslation("dashboard");
  if (!media.length && !uploads.length) return null;
  return (
    <div className="flex max-h-56 min-w-0 flex-col gap-1 overflow-y-auto">
      {[...media, ...uploads].map(item => {
        const id = "id" in item ? item.id : item.attachment_id;
        return (
          <div key={id} className="flex min-w-0 items-start gap-1 rounded-lg border bg-background/60 p-2">
            {"percent" in item ? (
              <div role="status" className="flex min-w-0 flex-1 items-center gap-2 text-xs">
                <span className="truncate">{item.name}</span>
                <progress className="ml-auto w-16" value={item.percent} max={100} aria-label={item.name} />
                {item.percent}%
              </div>
            ) : <Preview item={item} />}
            {onRemove && <button type="button" aria-label={t("chat_media_remove", { name: item.name })}
              className="shrink-0 rounded hover:bg-muted" onClick={() => onRemove(id)}><X className="size-4" aria-hidden /></button>}
          </div>
        );
      })}
    </div>
  );
}
